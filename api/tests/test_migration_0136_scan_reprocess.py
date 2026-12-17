"""Migration 0136 (reprocess scans): `scan_reprocess_jobs` and
`status_rule_executions.reprocess_job_id`.

The shape at head and the cascades are read on the shared test database. The upgrade and the
rollback run on a throwaway database (`<SS_TEST_DB>_m0136`) so the shared one stays at head.

Spec: docs/superpowers/specs/2026-12-16-reprocess-scans-design.md"""

import os

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from serversherpa.config import get_settings
from serversherpa.db.models import Initiative, ScanReprocessJob, StatusRuleExecution
from tests.test_migration_0099_kiosk_config import _alembic

THROWAWAY_DB = os.environ.get("SS_TEST_DB", "serversherpa_test") + "_m0136"

# column -> (udt_name, is_nullable, column_default) as Postgres reports them
COLUMNS = {
    "id": ("uuid", "NO", "gen_random_uuid()"),
    "initiative_id": ("uuid", "NO", None),
    "mode": ("text", "NO", None),
    "status": ("text", "NO", "'queued'::text"),
    "created_by": ("uuid", "YES", None),
    "scans_total": ("int4", "NO", "0"),
    "scans_done": ("int4", "NO", "0"),
    "results": ("jsonb", "YES", None),
    "error": ("text", "YES", None),
    "created_at": ("timestamptz", "NO", "now()"),
    "started_at": ("timestamptz", "YES", None),
    "finished_at": ("timestamptz", "YES", None),
}

JOB = ("INSERT INTO scan_reprocess_jobs (initiative_id, mode) "
       "VALUES (%s, 'dry_run') RETURNING id")
EXECUTION = ("INSERT INTO status_rule_executions (rule_name, conditions_met, reprocess_job_id) "
             "VALUES ('Rule A', true, %s) RETURNING id")


# ── the shape at head, on the shared database ──────────────────────

async def test_the_table_at_head(db):
    rows = (await db.execute(text(
        "SELECT column_name, udt_name, is_nullable, column_default "
        "FROM information_schema.columns WHERE table_name = 'scan_reprocess_jobs'"))).all()
    assert {name: (udt, nullable, default) for name, udt, nullable, default in rows} == COLUMNS

    # the foreign keys: the move takes its jobs along, a deleted person leaves them
    assert sorted((await db.execute(text(
        "SELECT confrelid::regclass::text, confdeltype::text FROM pg_constraint "
        "WHERE conrelid = 'scan_reprocess_jobs'::regclass AND contype = 'f'"))).all()) == [
        ("initiatives", "c"), ("people", "n")]

    # mode and status are checked
    checks = " ".join((await db.execute(text(
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
        "WHERE conrelid = 'scan_reprocess_jobs'::regclass AND contype = 'c'"))).scalars())
    for value in ("dry_run", "apply", "queued", "running", "done", "failed"):
        assert f"'{value}'" in checks

    indexes = dict((await db.execute(text(
        "SELECT indexname, indexdef FROM pg_indexes "
        "WHERE tablename = 'scan_reprocess_jobs'"))).all())
    assert "(initiative_id, created_at DESC)" in indexes["ix_scan_reprocess_jobs_initiative"]
    active = indexes["ix_scan_reprocess_jobs_active"]
    assert "(status)" in active and "queued" in active and "running" in active


async def test_the_execution_column_at_head(db):
    row = (await db.execute(text(
        "SELECT udt_name, is_nullable FROM information_schema.columns "
        "WHERE table_name = 'status_rule_executions' AND column_name = 'reprocess_job_id'"
    ))).one()
    assert tuple(row) == ("uuid", "YES")
    assert (await db.execute(text(
        "SELECT confrelid::regclass::text, confdeltype::text FROM pg_constraint "
        "WHERE conrelid = 'status_rule_executions'::regclass AND contype = 'f' "
        "AND confrelid = 'scan_reprocess_jobs'::regclass"))).all() == [
        ("scan_reprocess_jobs", "n")]
    assert (await db.execute(text(
        "SELECT 1 FROM pg_indexes WHERE tablename = 'status_rule_executions' "
        "AND indexdef LIKE '%(reprocess_job_id)%'"))).first() is not None


def test_the_models_mirror_the_table():
    table = ScanReprocessJob.__table__
    assert {c.name for c in table.columns} == set(COLUMNS)
    assert {c.name for c in table.columns if c.nullable} == {
        name for name, (_, nullable, _) in COLUMNS.items() if nullable == "YES"}
    assert table.columns["results"].type.__class__.__name__ == "JSONB"
    [fk] = table.columns["initiative_id"].foreign_keys
    assert (fk.column.table.name, fk.ondelete) == ("initiatives", "CASCADE")
    [fk] = table.columns["created_by"].foreign_keys
    assert (fk.column.table.name, fk.ondelete) == ("people", "SET NULL")
    [fk] = StatusRuleExecution.__table__.columns["reprocess_job_id"].foreign_keys
    assert (fk.column.table.name, fk.ondelete) == ("scan_reprocess_jobs", "SET NULL")


async def test_the_cascades(db):
    move = Initiative(name="Move A", initiative_type="move")
    other = Initiative(name="Move B", initiative_type="move")
    db.add_all([move, other])
    await db.flush()
    job = ScanReprocessJob(initiative_id=move.id, mode="apply")
    kept = ScanReprocessJob(initiative_id=other.id, mode="dry_run")
    db.add_all([job, kept])
    await db.flush()
    execution = StatusRuleExecution(rule_name="Rule A", conditions_met=True,
                                    reprocess_job_id=kept.id)
    db.add(execution)
    await db.commit()

    # deleting a job leaves its executions, unlinked
    await db.delete(kept)
    await db.commit()
    await db.refresh(execution)
    assert execution.reprocess_job_id is None

    # deleting the move deletes its jobs
    await db.delete(move)
    await db.commit()
    assert (await db.execute(text(
        "SELECT count(*) FROM scan_reprocess_jobs WHERE id = :id"), {"id": job.id})
    ).scalar_one() == 0


# ── the upgrade and the rollback, on a throwaway database ──────────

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


def _sync(url) -> str:
    return url.set(drivername="postgresql").render_as_string(hide_password=False)


def _has_column(conn) -> bool:
    return conn.execute(
        "SELECT 1 FROM information_schema.columns WHERE table_name = 'status_rule_executions' "
        "AND column_name = 'reprocess_job_id'").fetchone() is not None


def test_upgrade_adds_the_table_and_the_downgrade_drops_it(throwaway_url):
    sync = _sync(throwaway_url)
    _alembic(throwaway_url, "upgrade", "0135")
    with psycopg.connect(sync, autocommit=True) as conn:
        assert conn.execute("SELECT to_regclass('scan_reprocess_jobs')").fetchone()[0] is None
        assert not _has_column(conn)
        move = conn.execute("INSERT INTO initiatives (name, initiative_type) "
                            "VALUES ('Move', 'move') RETURNING id").fetchone()[0]

    _alembic(throwaway_url, "upgrade", "0136")
    with psycopg.connect(sync, autocommit=True) as conn:
        assert _has_column(conn)
        job = conn.execute(JOB, (move,)).fetchone()[0]
        status, total, done = conn.execute(
            "SELECT status, scans_total, scans_done FROM scan_reprocess_jobs").fetchone()
        assert (status, total, done) == ("queued", 0, 0)
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("INSERT INTO scan_reprocess_jobs (initiative_id, mode) "
                         "VALUES (%s, 'bogus')", (move,))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("INSERT INTO scan_reprocess_jobs (initiative_id, mode, status) "
                         "VALUES (%s, 'apply', 'bogus')", (move,))
        execution = conn.execute(EXECUTION, (job,)).fetchone()[0]

    _alembic(throwaway_url, "downgrade", "0135")
    with psycopg.connect(sync, autocommit=True) as conn:
        assert conn.execute("SELECT to_regclass('scan_reprocess_jobs')").fetchone()[0] is None
        assert not _has_column(conn)
        # the execution row stays
        assert conn.execute("SELECT id FROM status_rule_executions").fetchall() == [(execution,)]

    # and forward again: the table comes back empty
    _alembic(throwaway_url, "upgrade", "0136")
    with psycopg.connect(sync, autocommit=True) as conn:
        assert conn.execute("SELECT count(*) FROM scan_reprocess_jobs").fetchone() == (0,)
