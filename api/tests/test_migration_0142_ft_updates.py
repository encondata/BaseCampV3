"""Migration 0142: the F-T update columns, `initiatives.ft_matches` and
`initiative_assets.ft_updated_at`, `ft_location_changed`, `ft_changes`.

The shape at head is read on the shared test database. The upgrade and the
rollback run on a throwaway database (`<SS_TEST_DB>_m0142`) so the shared one
stays at head.

Spec: docs/superpowers/specs/2026-12-28-raw-ft-in-imports-design.md"""

import os

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from serversherpa.config import get_settings
from serversherpa.db.models import Initiative, InitiativeAsset
from tests.test_migration_0099_kiosk_config import _alembic

THROWAWAY_DB = os.environ.get("SS_TEST_DB", "serversherpa_test") + "_m0142"

# (table, column) -> (udt_name, is_nullable, column_default) as Postgres reports them
COLUMNS = {
    ("initiatives", "ft_matches"): ("jsonb", "YES", None),
    ("initiative_assets", "ft_updated_at"): ("timestamptz", "YES", None),
    ("initiative_assets", "ft_location_changed"): ("bool", "NO", "false"),
    ("initiative_assets", "ft_changes"): ("jsonb", "YES", None),
}
FIND_COLUMNS = ("SELECT table_name, column_name, udt_name, is_nullable, column_default "
                "FROM information_schema.columns "
                "WHERE table_name IN ('initiatives', 'initiative_assets') "
                "AND column_name LIKE 'ft\\_%'")


def _shape(rows):
    return {(table, column): tuple(rest) for table, column, *rest in rows}


async def test_the_columns_at_head(db):
    assert _shape((await db.execute(text(FIND_COLUMNS))).all()) == COLUMNS
    for model in (Initiative, InitiativeAsset):
        assert {c for table, c in COLUMNS if table == model.__tablename__} <= set(
            model.__table__.c.keys())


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
    _alembic(throwaway_url, "upgrade", "0141")
    with psycopg.connect(sync, autocommit=True) as conn:
        initiative = conn.execute(
            "INSERT INTO initiatives (name, initiative_type, status) "
            "VALUES ('Move', 'move', 'planned') RETURNING id").fetchone()[0]
        asset = conn.execute("INSERT INTO assets (legacy_id, name) VALUES (1, 'server') "
                             "RETURNING id").fetchone()[0]
        conn.execute("INSERT INTO initiative_assets (initiative_id, asset_id) VALUES (%s, %s)",
                     (initiative, asset))

        for _ in range(2):                  # up, back down, up again
            _alembic(throwaway_url, "upgrade", "0142")
            assert _shape(conn.execute(FIND_COLUMNS).fetchall()) == COLUMNS
            # a row that was there already has never been updated
            assert conn.execute(
                "SELECT ft_updated_at, ft_location_changed, ft_changes "
                "FROM initiative_assets").fetchall() == [(None, False, None)]
            _alembic(throwaway_url, "downgrade", "0141")
            assert conn.execute(FIND_COLUMNS).fetchall() == []
