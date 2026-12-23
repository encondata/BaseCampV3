"""How many times a worker has started a report run (`report_runs.attempts`).

A run whose worker stopped goes back in the queue. One that stops the worker itself used to do so
every 15 minutes with no end; the worker now counts each start here and fails the run after three
(reports/jobs.py). Runs already there start from 0.

Rolling back drops the count.

Revision ID: 0140
Revises: 0139
Create Date: 2026-12-22
"""
from collections.abc import Sequence

from alembic import op

revision: str = "0140"
down_revision: str | None = "0139"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE report_runs ADD COLUMN attempts integer NOT NULL DEFAULT 0")


def downgrade() -> None:
    op.execute("ALTER TABLE report_runs DROP COLUMN attempts")
