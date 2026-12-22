"""Migration 0138: when a status or a location became true (`status_at` on assets,
initiative_assets and containers, `location_at` on assets).

Run on a throwaway database (`<SS_TEST_DB>_m0138`) so the shared one stays at head."""

import os

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from serversherpa.config import get_settings
from serversherpa.db.models import Base
from tests.test_migration_0099_kiosk_config import _alembic

THROWAWAY_DB = os.environ.get("SS_TEST_DB", "serversherpa_test") + "_m0138"
COLUMNS = {("assets", "status_at"), ("assets", "location_at"),
           ("initiative_assets", "status_at"), ("containers", "status_at")}
FIND = ("SELECT table_name, column_name, is_nullable, data_type, column_default "
        "FROM information_schema.columns WHERE table_schema = 'public' "
        "AND table_name IN ('assets', 'initiative_assets', 'containers') "
        "AND column_name IN ('status_at', 'location_at')")


async def test_the_columns_at_head(db):
    rows = (await db.execute(text(FIND))).all()
    assert {(r.table_name, r.column_name) for r in rows} == COLUMNS
    assert {(r.is_nullable, r.data_type, r.column_default) for r in rows} == {
        ("YES", "timestamp with time zone", None)}
    for table, column in COLUMNS:
        assert Base.metadata.tables[table].c[column].nullable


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


def test_upgrade_over_existing_rows_and_downgrade(throwaway_url):
    sync = throwaway_url.set(drivername="postgresql").render_as_string(hide_password=False)
    _alembic(throwaway_url, "upgrade", "0137")
    with psycopg.connect(sync, autocommit=True) as conn:
        asset = conn.execute("INSERT INTO assets (serial_number, status) "
                             "VALUES ('SN-1', 'racked') RETURNING id").fetchone()[0]
        move = conn.execute("INSERT INTO initiatives (name, initiative_type) "
                            "VALUES ('Move M', 'move') RETURNING id").fetchone()[0]
        conn.execute("INSERT INTO initiative_assets (initiative_id, asset_id, status) "
                     "VALUES (%s, %s, 'racked')", (move, asset))
        # audited by a kiosk whose clock ran ahead, audited in time, never audited
        conn.execute("INSERT INTO containers (name, last_audit_at) VALUES "
                     "('fast', now() + interval '1 year'), "
                     "('fine', '2026-12-01T10:00:00Z'), ('never', NULL)")

    _alembic(throwaway_url, "upgrade", "0138")
    with psycopg.connect(sync, autocommit=True) as conn:
        assert {tuple(r[:2]) for r in conn.execute(FIND).fetchall()} == COLUMNS
        # what is already there has no known time
        assert conn.execute("SELECT status, status_at, location_at FROM assets").fetchall() == [
            ("racked", None, None)]
        assert conn.execute("SELECT status, status_at FROM initiative_assets").fetchall() == [
            ("racked", None)]
        assert conn.execute("SELECT count(*) FROM containers "
                            "WHERE status_at IS NOT NULL").fetchone() == (0,)
        # an audit in the future would refuse every real one until then
        assert dict(conn.execute(
            "SELECT name, last_audit_at <= now() FROM containers").fetchall()) == {
            "fast": True, "fine": True, "never": None}
        assert conn.execute("SELECT last_audit_at = '2026-12-01T10:00:00Z' FROM containers "
                            "WHERE name = 'fine'").fetchone() == (True,)

    _alembic(throwaway_url, "downgrade", "0137")
    with psycopg.connect(sync, autocommit=True) as conn:
        assert conn.execute(FIND).fetchall() == []
        assert conn.execute("SELECT status FROM assets").fetchall() == [("racked",)]
    _alembic(throwaway_url, "upgrade", "0138")
