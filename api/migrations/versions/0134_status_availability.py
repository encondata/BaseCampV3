"""status_values.availability: per-surface picker settings for asset statuses.

Each asset status gets {"portal", "kiosk_web", "kiosk_app"}, every value
"yes", "no" or "dev" (developers only). Existing asset rows are backfilled
from is_active (active -> all "yes", inactive -> all "no"). Rows of other
record types keep NULL.

Revision ID: 0134
Revises: 0133
Create Date: 2026-12-10
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0134"
down_revision: str | None = "0133"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Exposed as a constant so a test can run it against hand-made rows.
BACKFILL_SQL = """
UPDATE status_values SET availability = CASE WHEN is_active
  THEN '{"portal":"yes","kiosk_web":"yes","kiosk_app":"yes"}'
  ELSE '{"portal":"no","kiosk_web":"no","kiosk_app":"no"}' END::jsonb
WHERE record_type = 'asset'
"""


def upgrade() -> None:
    op.add_column("status_values", sa.Column(
        "availability", JSONB(), nullable=True))
    op.get_bind().execute(sa.text(BACKFILL_SQL))


def downgrade() -> None:
    op.drop_column("status_values", "availability")
