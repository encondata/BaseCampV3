"""report_runs queue helpers — same shape as imports/jobs.py: the table is
the queue, workers claim with FOR UPDATE SKIP LOCKED.

A run whose worker stopped stays "running". Every worker sweeps for those
(`recover_stale`), and several share one table, so a run is judged only by
its own age."""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.db.models import ReportRun

STALE_MINUTES = 15
MAX_ATTEMPTS = 3
GAVE_UP = (f"The report worker stopped {MAX_ATTEMPTS} times while making this report. "
           "Try fewer sections, or ask a developer to look at the log.")


@dataclass
class RecoveredRuns:
    requeued: list[uuid.UUID] = field(default_factory=list)
    failed: list[uuid.UUID] = field(default_factory=list)


async def claim_next(db: AsyncSession) -> ReportRun | None:
    """Claim the oldest queued run and count the try. Committed, so the
    count stands even when the run takes the worker down."""
    run = await db.scalar(
        select(ReportRun).where(ReportRun.status == "queued")
        .order_by(ReportRun.created_at).limit(1).with_for_update(skip_locked=True)
        .execution_options(populate_existing=True))
    if run is None:
        return None
    run.status = "running"
    run.started_at = datetime.now(UTC)
    run.attempts += 1
    await db.commit()
    return run


async def recover_stale(db: AsyncSession) -> RecoveredRuns:
    """Runs still 'running' past STALE_MINUTES lost their worker: they go
    back to the queue. Re-running is safe — nothing is written until the
    file is complete. A run that has been tried MAX_ATTEMPTS times fails
    instead: it may be the run that stops the worker.

    Returns the ids, for the worker to log and to tell who asked."""
    now = datetime.now(UTC)
    runs = (await db.scalars(
        select(ReportRun)
        .where(ReportRun.status == "running",
               ReportRun.started_at < now - timedelta(minutes=STALE_MINUTES))
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True))).all()
    recovered = RecoveredRuns()
    for run in runs:
        if run.attempts >= MAX_ATTEMPTS:
            run.status = "failed"
            run.error = GAVE_UP
            run.finished_at = now
            recovered.failed.append(run.id)
        else:
            run.status = "queued"
            run.started_at = None
            recovered.requeued.append(run.id)
    await db.commit()
    return recovered
