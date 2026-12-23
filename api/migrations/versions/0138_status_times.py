"""When a status or a location became true.

Kiosks send scans late, and the scan worker takes them in the order they arrive, so a scan taken
at 09:00 but received at 15:00 used to undo a 14:00 scan or a hand edit. These columns hold when
what a row says now became true, and a status rule refuses to write over something newer
(status_rules/recency.py):

- `assets.status_at`, `initiative_assets.status_at`, `containers.status_at`: the status.
- `assets.location_at`: the site and the location text, together.

All nullable and NULL on every existing row: unknown, which refuses nothing.

`containers.last_audit_at` is compared the same way from now on, and until now it took the scan's
own time as it came, so a kiosk with a fast clock may have left one in the future. That would
refuse every real audit until the date passes, so a future one becomes the time of this upgrade.

Requests read these three tables in every order, so no two of them may be locked at once: one that
had read `initiative_assets` and went on to `assets` deadlocked with the upgrade. Each statement
therefore commits on its own, outside the migration's transaction. One that stops partway (a lock
it can't get, a lost connection) leaves the finished statements in place and the revision as it
was; run the same command again and they are skipped. After a downgrade that stopped, that means
the downgrade: the revision still says 0138, so an upgrade would not put the columns back.

Rolling back drops the columns; an audit time brought back to now stays as it is.

Revision ID: 0138
Revises: 0137
Create Date: 2026-12-22
"""
from collections.abc import Sequence

from alembic import op

revision: str = "0138"
down_revision: str | None = "0137"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("ALTER TABLE assets ADD COLUMN IF NOT EXISTS status_at timestamptz, "
                   "ADD COLUMN IF NOT EXISTS location_at timestamptz")
        op.execute("ALTER TABLE initiative_assets ADD COLUMN IF NOT EXISTS status_at timestamptz")
        op.execute("ALTER TABLE containers ADD COLUMN IF NOT EXISTS status_at timestamptz")
        op.execute("UPDATE containers SET last_audit_at = now() WHERE last_audit_at > now()")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("ALTER TABLE containers DROP COLUMN IF EXISTS status_at")
        op.execute("ALTER TABLE initiative_assets DROP COLUMN IF EXISTS status_at")
        op.execute("ALTER TABLE assets DROP COLUMN IF EXISTS location_at, "
                   "DROP COLUMN IF EXISTS status_at")
