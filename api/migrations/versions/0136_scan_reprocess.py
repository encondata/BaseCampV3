"""Reprocess scans: `scan_reprocess_jobs` and `status_rule_executions.reprocess_job_id`.

- `scan_reprocess_jobs`: one row per developer-run replay of a move's last 24 hours of device
  scans through the status rules. `mode` is `dry_run` (report only) or `apply`; `status` moves
  queued -> running -> done or failed. `scans_total` and `scans_done` drive the progress bar;
  `results` holds the per-scan outcome report. Deleting the move (initiative) deletes its jobs
  (CASCADE); deleting the person who started one keeps the job (SET NULL).
- `status_rule_executions.reprocess_job_id`: the job that produced an execution row, so a
  replay's rule fires can be told apart from live ones. Deleting a job keeps its executions
  (SET NULL).

Rolling back drops the column and the table; executions keep their rows.

Design: docs/superpowers/specs/2026-12-16-reprocess-scans-design.md

Revision ID: 0136
Revises: 0135
Create Date: 2026-12-16
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision: str = "0136"
down_revision: str | None = "0135"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "scan_reprocess_jobs",
        sa.Column("id", UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("initiative_id", UUID(as_uuid=True),
                  sa.ForeignKey("initiatives.id", ondelete="CASCADE"), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="queued"),
        sa.Column("created_by", UUID(as_uuid=True),
                  sa.ForeignKey("people.id", ondelete="SET NULL")),
        sa.Column("scans_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("scans_done", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("results", JSONB()),
        sa.Column("error", sa.Text()),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("started_at", sa.TIMESTAMP(timezone=True)),
        sa.Column("finished_at", sa.TIMESTAMP(timezone=True)),
        sa.CheckConstraint("mode IN ('dry_run','apply')", name="ck_scan_reprocess_jobs_mode"),
        sa.CheckConstraint("status IN ('queued','running','done','failed')",
                           name="ck_scan_reprocess_jobs_status"),
    )
    op.execute("CREATE INDEX ix_scan_reprocess_jobs_initiative "
               "ON scan_reprocess_jobs (initiative_id, created_at DESC)")
    op.create_index("ix_scan_reprocess_jobs_active", "scan_reprocess_jobs", ["status"],
                    postgresql_where=sa.text("status IN ('queued','running')"))

    op.add_column("status_rule_executions", sa.Column(
        "reprocess_job_id", UUID(as_uuid=True),
        sa.ForeignKey("scan_reprocess_jobs.id", ondelete="SET NULL")))
    op.create_index("ix_status_rule_executions_reprocess_job_id", "status_rule_executions",
                    ["reprocess_job_id"])


def downgrade() -> None:
    op.drop_index("ix_status_rule_executions_reprocess_job_id", table_name="status_rule_executions")
    op.drop_column("status_rule_executions", "reprocess_job_id")
    op.drop_table("scan_reprocess_jobs")
