"""Migration 0137: one processed scan per kiosk `client_scan_id`
(`uq_processed_scans_client_scan_id`).

Run on a throwaway database (`<SS_TEST_DB>_m0137`) so the shared one stays at head."""

import os
import uuid

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from serversherpa.config import get_settings
from serversherpa.db.models import ProcessedScan
from tests.test_migration_0099_kiosk_config import _alembic

THROWAWAY_DB = os.environ.get("SS_TEST_DB", "serversherpa_test") + "_m0137"
INDEX = "uq_processed_scans_client_scan_id"

SCAN = ("INSERT INTO processed_scans (id, scanned_value, scan_type, scanned_at, "
        "match_type, asset_id, processed_at, client_scan_id) "
        "VALUES (%s, %s, 'barcode', now(), 'asset', %s, %s, %s)")


async def test_the_index_at_head(db):
    indexdef = (await db.execute(text(
        "SELECT indexdef FROM pg_indexes WHERE tablename = 'processed_scans' "
        "AND indexname = :name"), {"name": INDEX})).scalar_one()
    assert "UNIQUE" in indexdef and "(client_scan_id)" in indexdef
    assert "client_scan_id IS NOT NULL" in indexdef
    [index] = [i for i in ProcessedScan.__table__.indexes if i.name == INDEX]
    assert index.unique and [c.name for c in index.columns] == ["client_scan_id"]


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


def _has_index(conn) -> bool:
    return conn.execute("SELECT to_regclass(%s)", (INDEX,)).fetchone()[0] is not None


def test_upgrade_over_duplicates_and_downgrade(throwaway_url):
    sync = throwaway_url.set(drivername="postgresql").render_as_string(hide_password=False)
    _alembic(throwaway_url, "upgrade", "0136")
    twice, tied, once = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    low, high = uuid.UUID(int=1), uuid.UUID(int=2)
    with psycopg.connect(sync, autocommit=True) as conn:
        asset = conn.execute("INSERT INTO assets (serial_number) VALUES ('SN-1') "
                             "RETURNING id").fetchone()[0]
        for scan_id, value, processed_at, client_id in (
                # the later row goes in first and has the lower id
                (uuid.UUID(int=3), "later", "2026-12-02T00:00:00Z", twice),
                (uuid.UUID(int=4), "earlier", "2026-12-01T00:00:00Z", twice),
                (high, "tie-high", "2026-12-01T00:00:00Z", tied),
                (low, "tie-low", "2026-12-01T00:00:00Z", tied),
                (uuid.uuid4(), "once", "2026-12-01T00:00:00Z", once),
                (uuid.uuid4(), "hand-a", "2026-12-01T00:00:00Z", None),
                (uuid.uuid4(), "hand-b", "2026-12-01T00:00:00Z", None)):
            conn.execute(SCAN, (scan_id, value, asset, processed_at, client_id))

    _alembic(throwaway_url, "upgrade", "0137")
    with psycopg.connect(sync, autocommit=True) as conn:
        assert _has_index(conn)
        # no scan is deleted; the earliest (then lowest id) keeps the client id
        assert dict(conn.execute(
            "SELECT scanned_value, client_scan_id FROM processed_scans").fetchall()) == {
            "earlier": twice, "later": None, "tie-low": tied, "tie-high": None,
            "once": once, "hand-a": None, "hand-b": None}
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(SCAN, (uuid.uuid4(), "third", asset,
                                "2026-12-03T00:00:00Z", twice))

    _alembic(throwaway_url, "downgrade", "0136")
    with psycopg.connect(sync, autocommit=True) as conn:
        assert not _has_index(conn)
        assert conn.execute("SELECT count(*) FROM processed_scans").fetchone() == (7,)
        conn.execute(SCAN, (uuid.uuid4(), "third", asset, "2026-12-03T00:00:00Z", twice))
