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


# Raised inside the migration, so it stops right there, as a lost connection or a full disk would.
STOP = ("CREATE FUNCTION stop() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN RAISE EXCEPTION 'stopped here'; END $$")


def test_it_can_stop_at_any_step_and_run_again(throwaway_url):
    """Its statements commit one by one, so a run that stops leaves the finished ones, still
    stamped 0137 (or 0138, on the way down). Every run here starts from the last one's leftovers."""
    sync = throwaway_url.set(drivername="postgresql").render_as_string(hide_password=False)
    _alembic(throwaway_url, "upgrade", "0137")

    def stops(command, version, why):
        with pytest.raises(AssertionError, match=why):
            _alembic(throwaway_url, command, version)

    with psycopg.connect(sync, autocommit=True) as conn, psycopg.connect(sync) as request:
        conn.execute("INSERT INTO assets (serial_number, status) VALUES ('SN-1', 'racked')")
        conn.execute("INSERT INTO containers (name, last_audit_at) "
                     "VALUES ('fast', now() + interval '1 year')")
        conn.execute(STOP)

        def state():
            return (conn.execute("SELECT version_num FROM alembic_version").fetchone()[0],
                    {tuple(r[:2]) for r in conn.execute(FIND).fetchall()},
                    conn.execute("SELECT last_audit_at <= now() FROM containers").fetchone()[0])

        assets = {("assets", "status_at"), ("assets", "location_at")}
        roster = {("initiative_assets", "status_at")}

        # a request keeps one of the tables: the migration gives up waiting for it
        for table, done in (("assets", set()), ("initiative_assets", assets),
                            ("containers", assets | roster)):
            request.execute(f"SELECT 1 FROM {table}")
            stops("upgrade", "0138", "lock timeout")
            request.rollback()
            assert state() == ("0137", done, False)
        # the columns are all there, the audit times are not brought back
        conn.execute("CREATE TRIGGER stop BEFORE UPDATE ON containers "
                     "FOR EACH ROW EXECUTE FUNCTION stop()")
        stops("upgrade", "0138", "stopped here")
        conn.execute("DROP TRIGGER stop ON containers")
        assert state() == ("0137", COLUMNS, False)
        # everything is done but the stamp
        conn.execute("CREATE TRIGGER stop BEFORE UPDATE ON alembic_version "
                     "FOR EACH ROW EXECUTE FUNCTION stop()")
        stops("upgrade", "0138", "stopped here")
        assert state() == ("0137", COLUMNS, True)
        conn.execute("DROP TRIGGER stop ON alembic_version")
        # the old version is still running, and writes to what is there
        conn.execute("UPDATE assets SET status = 'in_transit'")
        _alembic(throwaway_url, "upgrade", "0138")
        assert state() == ("0138", COLUMNS, True)

        for table, left in (("containers", COLUMNS), ("initiative_assets", assets | roster),
                            ("assets", assets)):
            request.execute(f"SELECT 1 FROM {table}")
            stops("downgrade", "0137", "lock timeout")
            request.rollback()
            assert state() == ("0138", left, True)
        _alembic(throwaway_url, "downgrade", "0137")
        assert state() == ("0137", set(), True)
        _alembic(throwaway_url, "upgrade", "0138")
        assert state() == ("0138", COLUMNS, True)
        assert conn.execute("SELECT status, status_at FROM assets").fetchall() == [
            ("in_transit", None)]
