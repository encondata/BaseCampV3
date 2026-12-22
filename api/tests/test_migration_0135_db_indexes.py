"""Migration 0135: matcher, log, trigram and FK indexes added; six duplicates dropped."""

import os

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from serversherpa.config import get_settings
from tests.test_migration_0099_kiosk_config import _alembic

THROWAWAY_DB = os.environ.get("SS_TEST_DB", "serversherpa_test") + "_m0135"

# fragment after "CREATE INDEX <name> " as pg_indexes prints it
ADDED = {
    "ix_log_entries_at": "ON public.log_entries USING btree (at)",
    "ix_assets_name": "ON public.assets USING btree (name)",
    "ix_people_rfid_tag_lower": "ON public.people USING btree (lower(rfid_tag))",
    "ix_assets_name_trgm": "ON public.assets USING gin (((name)::text) gin_trgm_ops)",
    "ix_assets_serial_number_trgm":
        "ON public.assets USING gin (((serial_number)::text) gin_trgm_ops)",
    "ix_assets_rfid_tag_trgm": "ON public.assets USING gin (((rfid_tag)::text) gin_trgm_ops)",
    "ix_containers_name_trgm": "ON public.containers USING gin (((name)::text) gin_trgm_ops)",
    "ix_containers_rfid_tag_trgm":
        "ON public.containers USING gin (((rfid_tag)::text) gin_trgm_ops)",
    "ix_status_rule_executions_processed_scan_id":
        "ON public.status_rule_executions USING btree (processed_scan_id)",
    "ix_truck_containers_container_id":
        "ON public.truck_containers USING btree (container_id)",
}
# replaced by a unique index in 0139
LATER_REPLACED = {"ix_truck_containers_container_id"}
DROPPED = {
    "raw_scans_scanned_at_idx": "ON public.raw_scans USING btree (scanned_at DESC)",
    "initiative_assets_initiative_idx":
        "ON public.initiative_assets USING btree (initiative_id)",
    "initiative_people_initiative_idx":
        "ON public.initiative_people USING btree (initiative_id)",
    "initiative_links_parent_idx": "ON public.initiative_links USING btree (parent_id)",
    "device_dhcp_leases_device_idx": "ON public.device_dhcp_leases USING btree (device_id)",
    "site_survey_data_site_idx": "ON public.site_survey_data USING btree (site_id)",
}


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


async def _defs(db):
    return dict((await db.execute(text(
        "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public'"))).all())


async def test_added_indexes_exist_and_dropped_are_gone(db):
    defs = await _defs(db)
    for name, fragment in ADDED.items():
        if name not in LATER_REPLACED:
            assert defs[name].endswith(fragment), (name, defs[name])
    assert not set(DROPPED) & set(defs)


async def _explain(db, sql):
    await db.execute(text("SET LOCAL enable_seqscan = off"))
    rows = (await db.execute(text("EXPLAIN " + sql))).scalars()
    return "\n".join(rows)


async def test_planner_uses_the_matcher_indexes(db):
    plan = await _explain(db, "SELECT id FROM assets WHERE name = 'x' "
                              "AND archived_at IS NULL LIMIT 2")
    assert "ix_assets_name" in plan
    plan = await _explain(db, "SELECT id FROM people WHERE lower(rfid_tag) = 'abc' "
                              "AND archived_at IS NULL LIMIT 2")
    assert "ix_people_rfid_tag_lower" in plan


async def test_planner_uses_the_log_index(db):
    plan = await _explain(db, "DELETE FROM log_entries WHERE at < now() - interval '30 days'")
    assert "ix_log_entries_at" in plan


def test_downgrade_restores_the_old_indexes_and_upgrade_again(throwaway_url):
    _alembic(throwaway_url, "upgrade", "0135")
    _alembic(throwaway_url, "downgrade", "0134")
    sync = throwaway_url.set(drivername="postgresql").render_as_string(hide_password=False)
    with psycopg.connect(sync, autocommit=True) as conn:
        defs = dict(conn.execute(
            "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public'"
        ).fetchall())
    assert not set(ADDED) & set(defs)
    for name, fragment in DROPPED.items():
        assert defs[name].endswith(fragment), (name, defs[name])
    _alembic(throwaway_url, "upgrade", "0135")
    with psycopg.connect(sync, autocommit=True) as conn:
        names = {r[0] for r in conn.execute("SELECT indexname FROM pg_indexes").fetchall()}
    assert set(ADDED) <= names and not set(DROPPED) & names
