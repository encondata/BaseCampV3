"""Migration 0141: `label_refresh_queue`, the assets whose labels the label worker makes again
after a location update.

The shape at head and the cascades are read on the shared test database. The upgrade and the
rollback run on a throwaway database (`<SS_TEST_DB>_m0141`) so the shared one stays at head.

Spec: docs/superpowers/specs/2026-12-23-auto-generate-labels-design.md"""

import os

import psycopg
import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.engine import make_url

from serversherpa.config import get_settings
from serversherpa.db.models import Asset, Initiative, LabelRefresh
from tests.test_migration_0099_kiosk_config import _alembic

THROWAWAY_DB = os.environ.get("SS_TEST_DB", "serversherpa_test") + "_m0141"

# column -> (udt_name, is_nullable, column_default) as Postgres reports them
COLUMNS = {
    "id": ("uuid", "NO", "gen_random_uuid()"),
    "initiative_id": ("uuid", "NO", None),
    "asset_id": ("uuid", "NO", None),
    "created_at": ("timestamptz", "NO", "now()"),
}
FIND_COLUMNS = ("SELECT column_name, udt_name, is_nullable, column_default "
                "FROM information_schema.columns WHERE table_name = 'label_refresh_queue'")
# the primary key only: an edit adds its own row whatever is queued already
FIND_CONSTRAINTS = ("SELECT contype::text, coalesce(confrelid::regclass::text, ''), "
                    "confdeltype::text FROM pg_constraint "
                    "WHERE conrelid = 'label_refresh_queue'::regclass AND contype IN ('f','p','u')")
CONSTRAINTS = {("p", "-", " "), ("f", "assets", "c"), ("f", "initiatives", "c")}


async def test_the_table_at_head(db):
    rows = (await db.execute(text(FIND_COLUMNS))).all()
    assert {name: tuple(rest) for name, *rest in rows} == COLUMNS
    assert {tuple(row) for row in (await db.execute(text(FIND_CONSTRAINTS))).all()} == CONSTRAINTS

    assert set(LabelRefresh.__table__.c.keys()) == set(COLUMNS)
    assert not any(column.nullable for column in LabelRefresh.__table__.c)
    assert {(fk.column.table.name, fk.ondelete) for fk in LabelRefresh.__table__.foreign_keys} == {
        ("assets", "CASCADE"), ("initiatives", "CASCADE")}


async def test_deleting_an_asset_or_an_initiative_removes_its_rows(db):
    kept, gone = (Initiative(name=name, initiative_type="move", status="planned")
                  for name in ("Kept", "Gone"))
    server, moved = Asset(legacy_id=1, name="server"), Asset(legacy_id=2, name="moved")
    db.add_all([kept, gone, server, moved])
    await db.flush()
    for initiative in (kept, gone):
        for asset in (server, moved):
            db.add(LabelRefresh(initiative_id=initiative.id, asset_id=asset.id))
    await db.commit()

    await db.execute(delete(Asset).where(Asset.id == moved.id))
    await db.execute(delete(Initiative).where(Initiative.id == gone.id))
    await db.commit()

    left = (await db.execute(select(LabelRefresh.initiative_id, LabelRefresh.asset_id))).all()
    assert [tuple(row) for row in left] == [(kept.id, server.id)]


async def test_the_same_asset_can_be_queued_twice(db):
    initiative = Initiative(name="Move", initiative_type="move", status="planned")
    asset = Asset(legacy_id=1, name="server")
    db.add_all([initiative, asset])
    await db.flush()
    db.add_all([LabelRefresh(initiative_id=initiative.id, asset_id=asset.id) for _ in range(2)])
    await db.commit()
    assert await db.scalar(select(func.count()).select_from(LabelRefresh)) == 2


@pytest.fixture
def throwaway_url():
    assert THROWAWAY_DB.startswith("serversherpa_test")
    base = make_url(get_settings().database_url.get_secret_value())
    admin = base.set(drivername="postgresql", database="postgres").render_as_string(
        hide_password=False)
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{THROWAWAY_DB}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{THROWAWAY_DB}"')
    try:
        yield base.set(database=THROWAWAY_DB)
    finally:
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{THROWAWAY_DB}" WITH (FORCE)')


def test_upgrade_and_downgrade(throwaway_url):
    sync = throwaway_url.set(drivername="postgresql").render_as_string(hide_password=False)
    _alembic(throwaway_url, "upgrade", "0139")
    with psycopg.connect(sync, autocommit=True) as conn:
        initiative = conn.execute(
            "INSERT INTO initiatives (name, initiative_type, status) "
            "VALUES ('Move', 'move', 'planned') RETURNING id").fetchone()[0]
        asset = conn.execute("INSERT INTO assets (legacy_id, name) VALUES (1, 'server') "
                             "RETURNING id").fetchone()[0]
        _alembic(throwaway_url, "upgrade", "0140")
        assert conn.execute("SELECT to_regclass('label_refresh_queue')").fetchone()[0] is None

        for _ in range(2):                  # up, back down with a row queued, up again
            _alembic(throwaway_url, "upgrade", "0141")
            assert {name: tuple(rest) for name, *rest in
                    conn.execute(FIND_COLUMNS).fetchall()} == COLUMNS
            assert set(conn.execute(FIND_CONSTRAINTS).fetchall()) == CONSTRAINTS
            assert conn.execute("SELECT count(*) FROM label_refresh_queue").fetchone()[0] == 0
            conn.execute("INSERT INTO label_refresh_queue (initiative_id, asset_id) "
                         "VALUES (%s, %s)", (initiative, asset))
            _alembic(throwaway_url, "downgrade", "0140")
            assert conn.execute("SELECT to_regclass('label_refresh_queue')").fetchone()[0] is None

        # the move and the asset it pointed at are untouched
        assert conn.execute("SELECT count(*) FROM initiatives").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM assets").fetchone()[0] == 1
