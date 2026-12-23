"""label_generation_runs queue helpers — same shape as reports/jobs.py:
the table is the queue, `label-worker` claims with FOR UPDATE SKIP
LOCKED.

Unlike report runs (which carry a hard RUN_TIMEOUT_SECONDS on the single
build() call), a label run has no timeout — a large roster times several
label types can legitimately run past a naive "started more than 15
minutes ago" cutoff. So staleness is judged on `heartbeat_at`, which the
runner bumps at every batch flush (jobs.claim_next also stamps it at
claim time, before the first batch), not on `started_at`: a run that is
still actively making progress is never mistaken for a dead worker's
abandoned row.

Two label workers can share a database (two-slot environments always do).
A claim gives a queued run to one of them, and the initiative's lock
(`lock_labels`), with the refresh leaving out initiatives that have a run
going, keeps a refresh from writing labels a run or another refresh is
writing. What `requeue_stale` still can't tell apart is a worker that died
and one that is alive but has not finished a batch for STALE_MINUTES: the
other worker can then claim the run while the first is still at it. Each
label is still stored once (an upsert), but the run's counters are those of
whoever wrote last, and a label can end up with the location the first
worker read (it reads as out of date). Ruling that out takes real
per-worker leasing."""

import os
import socket
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.db.models import LabelGenerationRun

STALE_MINUTES = 15


# One transaction-scoped advisory lock per initiative, keyed by its id
# (namespaced so it can't collide with any other advisory lock user). A
# refresh (refresh.py) holds it while it writes the initiative's labels; a
# run waits for it once, before it reads its roster (runner.py).
_LABELS_KEY = "hashtextextended('generated_labels:' || :initiative_id, 0)"
_LOCK_LABELS_SQL = text(f"SELECT pg_advisory_xact_lock({_LABELS_KEY})")
_TRY_LOCK_LABELS_SQL = text(f"SELECT pg_try_advisory_xact_lock({_LABELS_KEY})")


async def lock_labels(db: AsyncSession, initiative_id: uuid.UUID) -> None:
    """Wait for the initiative's label lock, then hold it until the
    transaction ends."""
    await db.execute(_LOCK_LABELS_SQL, {"initiative_id": str(initiative_id)})


async def try_lock_labels(db: AsyncSession, initiative_id: uuid.UUID) -> bool:
    """`lock_labels` without the wait: False when another transaction has it."""
    return bool(await db.scalar(_TRY_LOCK_LABELS_SQL, {"initiative_id": str(initiative_id)}))


def _worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


async def claim_next(db: AsyncSession) -> LabelGenerationRun | None:
    run = await db.scalar(
        select(LabelGenerationRun).where(LabelGenerationRun.status == "queued")
        .order_by(LabelGenerationRun.created_at).limit(1).with_for_update(skip_locked=True))
    if run is None:
        return None
    now = datetime.now(UTC)
    run.status = "running"
    run.started_at = now
    run.heartbeat_at = now
    run.worker_id = _worker_id()
    await db.commit()
    return run


async def requeue_stale(db: AsyncSession) -> int:
    """A worker crashed mid-run: runs still 'running' whose heartbeat (or,
    absent one, started_at — a run claimed by an older worker build that
    never wrote a heartbeat) is older than STALE_MINUTES go back to the
    queue. Re-running is safe — regeneration upserts, and already-written
    `generated_labels` rows just get overwritten again."""
    cutoff = datetime.now(UTC) - timedelta(minutes=STALE_MINUTES)
    liveness = func.coalesce(LabelGenerationRun.heartbeat_at, LabelGenerationRun.started_at)
    runs = (await db.scalars(
        select(LabelGenerationRun).where(
            LabelGenerationRun.status == "running", liveness < cutoff)
        .with_for_update(skip_locked=True))).all()
    for run in runs:
        run.status = "queued"
        run.started_at = None
        run.heartbeat_at = None
        run.worker_id = None
    await db.commit()
    return len(runs)
