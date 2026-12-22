"""Migration 0140: `report_runs.attempts`, how many times a worker has started the run.

Run on a throwaway database (`<SS_TEST_DB>_m0140`) so the shared one stays at head."""

import os
import uuid

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from serversherpa.config import get_settings
from serversherpa.db.models import ReportRun
from tests.test_migration_0099_kiosk_config import _alembic

THROWAWAY_DB = os.environ.get("SS_TEST_DB", "serversherpa_test") + "_m0140"
FIND = ("SELECT is_nullable, data_type, column_default FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'report_runs' "
        "AND column_name = 'attempts'")
HEAD = ("NO", "integer", "0")


async def test_the_column_at_head(db):
    assert [tuple(r) for r in (await db.execute(text(FIND))).all()] == [HEAD]
    assert not ReportRun.__table__.c.attempts.nullable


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


def test_upgrade_over_existing_runs_and_downgrade(throwaway_url):
    sync = throwaway_url.set(drivername="postgresql").render_as_string(hide_password=False)
    _alembic(throwaway_url, "upgrade", "0139")
    with psycopg.connect(sync, autocommit=True) as conn:
        person = conn.execute("INSERT INTO people (first_name, last_name) VALUES ('Rae', 'R') "
                              "RETURNING id").fetchone()[0]
        definition = conn.execute("SELECT id FROM report_definitions LIMIT 1").fetchone()[0]

        def add(status: str) -> uuid.UUID:
            # as a worker or an API that doesn't know the column yet does it
            return conn.execute(
                "INSERT INTO report_runs (definition_id, report_type, requested_by, status) "
                "VALUES (%s, 'move_report', %s, %s) RETURNING id",
                (definition, person, status)).fetchone()[0]

        before = {add(status): status for status in ("queued", "running", "completed", "failed")}

        _alembic(throwaway_url, "upgrade", "0140")
        assert conn.execute(FIND).fetchall() == [HEAD]
        # a run that is there already, or that the old version still adds, has no tries yet
        before[add("queued")] = "queued"
        assert {r[0]: r[1:] for r in conn.execute(
            "SELECT id, status, attempts FROM report_runs").fetchall()} == {
                run_id: (status, 0) for run_id, status in before.items()}

        _alembic(throwaway_url, "downgrade", "0139")
        assert conn.execute(FIND).fetchall() == []
        assert dict(conn.execute("SELECT id, status FROM report_runs").fetchall()) == before
        _alembic(throwaway_url, "upgrade", "0140")
        assert conn.execute(FIND).fetchall() == [HEAD]
