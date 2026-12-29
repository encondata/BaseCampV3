"""What an updated From-To changed, and the column matches it was read with.

- `initiatives.ft_matches`: the move's remembered From-To column matches.
- `initiative_assets.ft_updated_at`, `ft_location_changed`, `ft_changes`: the latest updated
  From-To that changed the row, whether it moved the destination, and what it changed.

The new columns are NULL (or false) on every existing row: never updated.

Each statement commits on its own, outside the migration's transaction, so no two of the tables
are locked at once (see 0138). One that stops partway leaves the finished statements in place and
the revision as it was; run the same command again and they are skipped.

Rolling back drops the columns and what they recorded.

Revision ID: 0142
Revises: 0141
Create Date: 2026-12-28
"""
from collections.abc import Sequence

from alembic import op

revision: str = "0142"
down_revision: str | None = "0141"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("ALTER TABLE initiatives ADD COLUMN IF NOT EXISTS ft_matches jsonb")
        op.execute("ALTER TABLE initiative_assets "
                   "ADD COLUMN IF NOT EXISTS ft_updated_at timestamptz, "
                   "ADD COLUMN IF NOT EXISTS ft_location_changed boolean NOT NULL DEFAULT false, "
                   "ADD COLUMN IF NOT EXISTS ft_changes jsonb")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("ALTER TABLE initiative_assets DROP COLUMN IF EXISTS ft_changes, "
                   "DROP COLUMN IF EXISTS ft_location_changed, "
                   "DROP COLUMN IF EXISTS ft_updated_at")
        op.execute("ALTER TABLE initiatives DROP COLUMN IF EXISTS ft_matches")
