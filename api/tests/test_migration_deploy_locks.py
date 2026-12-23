"""A deploy migrates while the old version still answers (migrations/env.py).

Each migration commits on its own and never waits for a lock longer than 5 seconds, so the
migrate step can't deadlock with a request, or hang behind one. The requests here are second
connections that hold real locks.

Run on a throwaway database (`<SS_TEST_DB>_mlocks`) so the shared one stays at head."""

import os
import subprocess
import threading
import time

import psycopg
import pytest
from sqlalchemy.engine import make_url

from serversherpa.config import get_settings
from tests.test_migration_0099_kiosk_config import API_DIR, _alembic

THROWAWAY_DB = os.environ.get("SS_TEST_DB", "serversherpa_test") + "_mlocks"
BEFORE = "0136"         # the release before the four migrations below
AFTER = "0140"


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


def _version(conn) -> str:
    return conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]


class Migrating(threading.Thread):
    """One alembic command, while the test plays the request beside it."""

    def __init__(self, url, *args):
        super().__init__()
        self.url, self.args, self.failed = url, args, []

    def run(self):
        try:
            _alembic(self.url, *self.args)
        except AssertionError as exc:
            self.failed.append(str(exc))

    def waits_for(self, watch, table: str) -> None:
        """Until the migration waits for `table`'s lock."""
        deadline = time.monotonic() + 60
        while not watch.execute(
                "SELECT 1 FROM pg_locks JOIN pg_stat_activity USING (pid) "
                "WHERE NOT granted AND relation = %s::regclass "
                "AND wait_event_type = 'Lock' AND datname = current_database()",
                (table,)).fetchone():
            assert self.is_alive() and time.monotonic() < deadline, (table, self.failed)
            time.sleep(0.02)


# What a request of the old version has read, the table the migration then waits for, and what
# the request reads or writes next.
REQUESTS = [
    # a scan worker: the asset, then its processed scan (0137 locks the scans, 0138 the assets)
    pytest.param("SELECT status FROM assets", "assets",
                 "INSERT INTO processed_scans (scanned_value, scan_type, match_type, asset_id, "
                 "scanned_at, processed_at) "
                 "SELECT 'SN-1', 'barcode', 'asset', id, now(), now() FROM assets",
                 id="scan worker"),
    # a move's roster: the rows, then their assets (0138 changes both tables)
    pytest.param("SELECT status FROM initiative_assets", "initiative_assets",
                 "SELECT status FROM assets", id="roster"),
    # a truck's page: its links, then the crates (0138 changes containers, 0139 locks the links)
    pytest.param("SELECT * FROM truck_containers", "truck_containers",
                 "SELECT status FROM containers", id="truck page"),
]


@pytest.mark.parametrize(("first", "table", "then"), REQUESTS)
def test_a_request_gets_its_answer_while_the_release_migrates(throwaway_url, first, table, then):
    _alembic(throwaway_url, "upgrade", BEFORE)
    with (psycopg.connect(_sync(throwaway_url), autocommit=True) as watch,
          psycopg.connect(_sync(throwaway_url)) as request):
        watch.execute("INSERT INTO assets (serial_number) VALUES ('SN-1')")
        request.execute(first)
        migrating = Migrating(throwaway_url, "upgrade", AFTER)
        migrating.start()
        migrating.waits_for(watch, table)
        # had the migration still held this table, each would wait for the other
        request.execute(then)
        request.commit()
        migrating.join(60)
        assert migrating.failed == [] and not migrating.is_alive()
        assert _version(watch) == AFTER


def test_a_lock_wait_times_out_and_the_next_run_goes_on_from_there(throwaway_url):
    """A request that never lets go of a truck's links stops 0139, and only 0139: what came
    before it is in place and stamped."""
    _alembic(throwaway_url, "upgrade", BEFORE)
    with (psycopg.connect(_sync(throwaway_url), autocommit=True) as watch,
          psycopg.connect(_sync(throwaway_url)) as request):
        request.execute("SELECT * FROM truck_containers")
        migrating = Migrating(throwaway_url, "upgrade", AFTER)
        migrating.start()
        migrating.waits_for(watch, "truck_containers")
        assert watch.execute(
            "SELECT count(*) FROM pg_locks WHERE granted AND mode = 'AccessExclusiveLock' "
            "AND relation = 'containers'::regclass").fetchone() == (0,)
        migrating.join(60)      # the request still holds its lock
        assert not migrating.is_alive()
        assert len(migrating.failed) == 1 and "lock timeout" in migrating.failed[0]
        assert _version(watch) == "0138"
        assert watch.execute("SELECT to_regclass('uq_processed_scans_client_scan_id'), "
                             "to_regclass('ix_truck_containers_container_id')").fetchone() == (
            "uq_processed_scans_client_scan_id", "ix_truck_containers_container_id")

        request.rollback()
        _alembic(throwaway_url, "upgrade", AFTER)
        assert _version(watch) == AFTER


def _sql(url, *args) -> list[str]:
    env = {**os.environ, "SS_DATABASE_URL": url.render_as_string(hide_password=False)}
    result = subprocess.run([str(API_DIR / ".venv/bin/alembic"), *args, "--sql"], cwd=API_DIR,
                            env=env, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr[-2000:]
    return [line for line in result.stdout.splitlines() if line]


def test_the_sql_script_commits_the_same_way(throwaway_url):
    """`--sql`: a transaction per migration, and 0138's statements outside one. Run with psql or
    psycopg, the script takes a database to head and back."""
    up = _sql(throwaway_url, "upgrade", f"{BEFORE}:{AFTER}")
    down = _sql(throwaway_url, "downgrade", f"{AFTER}:{BEFORE}")
    for script in (up, down):
        # four migrations, and 0138 commits before its statements and begins again after them
        assert script.count("BEGIN;") == script.count("COMMIT;") == 5
        assert script[0] == "BEGIN;" and script[-1] == "COMMIT;"
        start = next(i for i, line in enumerate(script) if line.startswith("ALTER TABLE assets"))
        transaction = [line for line in script[:start] if line in ("BEGIN;", "COMMIT;")]
        assert transaction[-1] == "COMMIT;"

    _alembic(throwaway_url, "upgrade", BEFORE)
    with psycopg.connect(_sync(throwaway_url), autocommit=True) as conn:
        for script, end in ((up, AFTER), (down, BEFORE)):
            for statement in "\n".join(script).split(";\n"):
                conn.execute(statement)
            assert _version(conn) == end
