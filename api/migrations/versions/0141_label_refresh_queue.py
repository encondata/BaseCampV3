"""The assets whose labels to generate again after a location update (`label_refresh_queue`).

With System settings › Labels › Auto generate labels on location update on, an edit that moves an
asset on an initiative adds a row here in its own transaction, and `label-worker` makes the labels
and deletes the row (labels/generate/refresh.py). There is no unique constraint on purpose: an
edit made while the worker is on an earlier row of the same asset adds its own row, and never
waits for the worker's lock. Deleting the asset or the initiative deletes its rows (CASCADE).

Rolling back drops the table; the labels it held rows for stay as they are, out of date.

Design: docs/superpowers/specs/2026-12-23-auto-generate-labels-design.md

Revision ID: 0141
Revises: 0140
Create Date: 2026-12-23
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0141"
down_revision: str | None = "0140"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "label_refresh_queue",
        sa.Column("id", UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("initiative_id", UUID(as_uuid=True),
                  sa.ForeignKey("initiatives.id", ondelete="CASCADE"), nullable=False),
        sa.Column("asset_id", UUID(as_uuid=True),
                  sa.ForeignKey("assets.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
    )


def downgrade() -> None:
    op.drop_table("label_refresh_queue")
