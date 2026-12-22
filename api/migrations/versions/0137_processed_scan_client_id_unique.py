"""One processed scan per kiosk `client_scan_id`.

`raw_scans` drops a resent scan only while the raw row still exists; the scan worker deletes it
once it has matched, so a later resend used to be processed again. The worker now drops a scan
it has already processed, and `uq_processed_scans_client_scan_id` (unique, only where
`client_scan_id` is set) is the backstop and serves that lookup.

Databases may already hold the same id on several processed scans. Before the index is built,
the earliest of them (by `processed_at`, then `id`) keeps the id and the others get NULL. No
scan is deleted.

Rolling back drops the index; ids cleared by the upgrade stay cleared.

Revision ID: 0137
Revises: 0136
Create Date: 2026-12-22
"""
from collections.abc import Sequence

from alembic import op

revision: str = "0137"
down_revision: str | None = "0136"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # A worker still running while we upgrade must not add a duplicate between
    # the clean-up and the index; readers carry on.
    op.execute("LOCK TABLE processed_scans IN SHARE ROW EXCLUSIVE MODE")
    op.execute("""
        UPDATE processed_scans SET client_scan_id = NULL
        WHERE id IN (
            SELECT id FROM (
                SELECT id, row_number() OVER (
                    PARTITION BY client_scan_id ORDER BY processed_at, id) AS n
                FROM processed_scans
                WHERE client_scan_id IS NOT NULL) ranked
            WHERE n > 1)
    """)
    op.execute("CREATE UNIQUE INDEX uq_processed_scans_client_scan_id "
               "ON processed_scans (client_scan_id) WHERE client_scan_id IS NOT NULL")


def downgrade() -> None:
    op.execute("DROP INDEX uq_processed_scans_client_scan_id")
