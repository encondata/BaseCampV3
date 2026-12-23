"""Migration 0139: a crate is on one truck at most (`uq_truck_containers_container_id`, in place
of 0135's plain index).

Run on a throwaway database (`<SS_TEST_DB>_m0139`) so the shared one stays at head."""

import os
import threading
import time
import uuid

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from serversherpa.config import get_settings
from serversherpa.db.models import TruckContainer
from tests.test_migration_0099_kiosk_config import _alembic

THROWAWAY_DB = os.environ.get("SS_TEST_DB", "serversherpa_test") + "_m0139"
UNIQUE = "uq_truck_containers_container_id"
PLAIN = "ix_truck_containers_container_id"
NOTE = "The crate was on two trucks; the most recent one keeps it."


async def test_the_index_at_head(db):
    defs = dict((await db.execute(text(
        "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'truck_containers'"))).all())
    assert "UNIQUE" in defs[UNIQUE] and defs[UNIQUE].endswith("(container_id)")
    assert PLAIN not in defs
    [index] = [i for i in TruckContainer.__table__.indexes if i.name == UNIQUE]
    assert index.unique and [c.name for c in index.columns] == ["container_id"]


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


LINK = "INSERT INTO truck_containers (truck_id, container_id, added_at) VALUES (%s, %s, %s)"
LINKS = ("SELECT c.name, t.name FROM truck_containers tc "
         "JOIN containers c ON c.id = tc.container_id JOIN trucks t ON t.id = tc.truck_id "
         "ORDER BY c.name, t.name")


def _indexes(conn):
    return {name: definition for name, definition in conn.execute(
        "SELECT indexname, indexdef FROM pg_indexes "
        "WHERE tablename = 'truck_containers'").fetchall()}


def test_upgrade_over_crates_on_several_trucks_and_downgrade(throwaway_url):
    sync = throwaway_url.set(drivername="postgresql").render_as_string(hide_password=False)
    _alembic(throwaway_url, "upgrade", "0138")
    with psycopg.connect(sync, autocommit=True) as conn:
        trucks = {name: uuid.UUID(int=n) for n, name in enumerate(("A", "B", "C"), start=1)}
        for name, truck_id in trucks.items():
            # an archived truck counts like any other
            conn.execute("INSERT INTO trucks (id, name, archived_at) VALUES (%s, %s, %s)",
                         (truck_id, name, "2026-12-01T00:00:00Z" if name == "C" else None))
        crates = {name: conn.execute("INSERT INTO containers (name) VALUES (%s) RETURNING id",
                                     (name,)).fetchone()[0]
                  for name in ("once", "thrice", "tied", "twice")}
        for truck, crate, added in (
                ("A", "once", "2026-12-01T00:00:00Z"),
                # the latest link goes in first
                ("A", "twice", "2026-12-03T00:00:00Z"), ("B", "twice", "2026-12-02T00:00:00Z"),
                ("A", "thrice", "2026-12-01T00:00:00Z"), ("B", "thrice", "2026-12-02T00:00:00Z"),
                ("C", "thrice", "2026-12-03T00:00:00Z"),
                # the same moment: the lower truck id, the one every screen already shows
                ("B", "tied", "2026-12-01T00:00:00Z"), ("A", "tied", "2026-12-01T00:00:00Z")):
            conn.execute(LINK, (trucks[truck], crates[crate], added))
        # renamed since it was loaded: the audit row has the name it has now
        conn.execute("UPDATE containers SET name = 'twice renamed' WHERE name = 'twice'")

    _alembic(throwaway_url, "upgrade", "0139")
    with psycopg.connect(sync, autocommit=True) as conn:
        assert conn.execute(LINKS).fetchall() == [
            ("once", "A"), ("thrice", "C"), ("tied", "A"), ("twice renamed", "A")]
        rows = conn.execute(
            "SELECT entity_id, actor_person_id, entity_type, action, changes FROM audit_log "
            "ORDER BY entity_id, changes->'containers'->'from'->>0").fetchall()
        assert rows == [
            (str(trucks[truck]), None, "truck", "update",
             {"containers": {"from": [crate], "to": []}, "note": NOTE})
            for truck, crate in (("A", "thrice"), ("B", "thrice"), ("B", "tied"),
                                 ("B", "twice renamed"))]
        assert PLAIN not in _indexes(conn) and "UNIQUE" in _indexes(conn)[UNIQUE]
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(LINK, (trucks["B"], crates["once"], "2026-12-04T00:00:00Z"))

    _alembic(throwaway_url, "downgrade", "0138")
    with psycopg.connect(sync, autocommit=True) as conn:
        assert UNIQUE not in _indexes(conn)
        assert _indexes(conn)[PLAIN] == (
            f"CREATE INDEX {PLAIN} ON public.truck_containers USING btree (container_id)")
        assert len(conn.execute(LINKS).fetchall()) == 4      # what was taken off stays off
        conn.execute(LINK, (trucks["B"], crates["once"], "2026-12-04T00:00:00Z"))


@pytest.mark.parametrize(("command", "start", "end"),
                         [("upgrade", "0138", "0139"), ("downgrade", "0139", "0138")])
def test_a_request_that_read_the_table_can_still_write(throwaway_url, command, start, end):
    """The old API still runs during a deploy. A request of its has read the links when the
    migration starts, and writes one while the migration waits for it: had the migration locked
    out writers first and readers later, each would wait for the other."""
    sync = throwaway_url.set(drivername="postgresql").render_as_string(hide_password=False)
    _alembic(throwaway_url, "upgrade", start)
    failed = []

    def migrate():
        try:
            _alembic(throwaway_url, command, end)
        except AssertionError as exc:
            failed.append(str(exc))

    with psycopg.connect(sync, autocommit=True) as watch, psycopg.connect(sync) as request:
        truck = watch.execute("INSERT INTO trucks (name) VALUES ('A') RETURNING id").fetchone()[0]
        crate = watch.execute(
            "INSERT INTO containers (name) VALUES ('1') RETURNING id").fetchone()[0]
        assert request.execute(LINKS).fetchall() == []
        migrating = threading.Thread(target=migrate)
        migrating.start()
        deadline = time.monotonic() + 60
        while not watch.execute("SELECT 1 FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                                "AND datname = current_database()").fetchone():
            assert migrating.is_alive() and time.monotonic() < deadline, failed
            time.sleep(0.02)
        request.execute(LINK, (truck, crate, "2026-12-01T00:00:00Z"))
        request.commit()
        migrating.join(60)
        assert failed == [] and not migrating.is_alive()
        assert watch.execute(LINKS).fetchall() == [("1", "A")]
        assert (UNIQUE in _indexes(watch)) is (end == "0139")
