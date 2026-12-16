"""Indexes for the scan matcher, log retention, search and foreign keys.

Matcher indexes (SS-545): assets.name and lower(people.rfid_tag) get btree
indexes so the matcher's name and badge tiers stop scanning whole tables.

Log retention (SS-546): log_entries.at gets an index so the retention delete
finds old rows without a sequential scan.

Trigram search (SS-555): GIN trigram indexes on the asset and container name,
serial and RFID columns. The columns are CITEXT, so each index is on the
text cast; queries must cast too (CAST(col AS TEXT) ILIKE ...) to use them.

Foreign key lookups (SS-559): status_rule_executions.processed_scan_id and
truck_containers.container_id get indexes for cascade and join lookups.

Dropped duplicates (SS-559): six single-column indexes that are the leading
prefix of a unique index on the same table. The downgrade recreates them.

Revision ID: 0135
Revises: 0134
Create Date: 2026-12-16
"""
from collections.abc import Sequence

from alembic import op

revision: str = "0135"
down_revision: str | None = "0134"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (name, table, column list) for the plain btree indexes.
_BTREE = [
    ("ix_log_entries_at", "log_entries", "at"),
    ("ix_assets_name", "assets", "name"),
    ("ix_people_rfid_tag_lower", "people", "(lower(rfid_tag))"),
    ("ix_status_rule_executions_processed_scan_id", "status_rule_executions",
     "processed_scan_id"),
    ("ix_truck_containers_container_id", "truck_containers", "container_id"),
]

# (name, table, column) for the GIN trigram indexes on the CITEXT columns.
_TRGM = [
    ("ix_assets_name_trgm", "assets", "name"),
    ("ix_assets_serial_number_trgm", "assets", "serial_number"),
    ("ix_assets_rfid_tag_trgm", "assets", "rfid_tag"),
    ("ix_containers_name_trgm", "containers", "name"),
    ("ix_containers_rfid_tag_trgm", "containers", "rfid_tag"),
]

# name -> (table, definition after "ON <table> USING btree"), each covered by
# a unique index that starts with the same column.
_DROPPED = [
    ("raw_scans_scanned_at_idx", "raw_scans", "(scanned_at DESC)"),
    ("initiative_assets_initiative_idx", "initiative_assets", "(initiative_id)"),
    ("initiative_people_initiative_idx", "initiative_people", "(initiative_id)"),
    ("initiative_links_parent_idx", "initiative_links", "(parent_id)"),
    ("device_dhcp_leases_device_idx", "device_dhcp_leases", "(device_id)"),
    ("site_survey_data_site_idx", "site_survey_data", "(site_id)"),
]


def upgrade() -> None:
    for name, table, cols in _BTREE:
        cols = cols if cols.startswith("(") else f"({cols})"
        op.execute(f"CREATE INDEX {name} ON {table} USING btree {cols}")
    for name, table, col in _TRGM:
        op.execute(f"CREATE INDEX {name} ON {table} USING gin "
                   f"(({col}::text) gin_trgm_ops)")
    for name, _table, _defn in _DROPPED:
        op.execute(f"DROP INDEX {name}")


def downgrade() -> None:
    for name, table, defn in _DROPPED:
        op.execute(f"CREATE INDEX {name} ON {table} USING btree {defn}")
    for name, _table, _col in [*_TRGM, *_BTREE]:
        op.execute(f"DROP INDEX {name}")
