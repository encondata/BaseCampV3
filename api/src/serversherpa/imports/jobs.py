"""Import job queue helpers. The queue is the import_jobs table itself:
the API inserts queued rows; worker processes claim them with
FOR UPDATE SKIP LOCKED so any number of workers can run without a broker.

A job whose worker died stays "running". Every worker sweeps for those once
a minute (`recover_stale`), and several workers share one table, so a job is
judged only by its own heartbeat: the worker on it keeps `progress_at` fresh
(`beat`), whatever the job is doing."""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import String, cast, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from serversherpa.assets.bulk_update import KIND as ASSET_BULK_UPDATE
from serversherpa.db.models import ImportJob
from serversherpa.imports import move_setup
from serversherpa.imports.job_options import FIRST_STARTED, REQUEUES

STALE_MINUTES = 10
GIVE_UP_HOURS = 2
MAX_REQUEUES = 3
BEAT_SECONDS = 60
RECOVER_SECONDS = 60
STALE_DRAFT_HOURS = 24

# the error code of a job that was given up on. The portal words it, one
# sentence per tool (lib/moveAssetImport.ts, lib/assetBulk.ts).
INTERRUPTED = "interrupted"


@dataclass(frozen=True)
class GivenUpJob:
    """What the notice to its owner needs, read before the sweep commits: a
    read after that can fail, and no later sweep finds the job again."""
    id: uuid.UUID
    kind: str
    phase: str
    created_by: uuid.UUID | None


@dataclass
class RecoveredJobs:
    requeued: list[uuid.UUID] = field(default_factory=list)
    failed: list[GivenUpJob] = field(default_factory=list)
    cancelled: list[uuid.UUID] = field(default_factory=list)


def finish(job: ImportJob, status: str, error: str | None = None) -> None:
    job.status = status
    job.error = error
    job.finished_at = datetime.now(UTC)


def fail(job: ImportJob, kind: str, error: str) -> None:
    """End a job that stopped without an ending of its own: it crashed, or
    its worker never came back. `kind` is passed in because a rollback
    expires the row, and it can't be read then."""
    if kind == move_setup.KIND:
        # one transaction, so nothing was created; the draft stays editable
        # (payload kept, a sentence code)
        move_setup.mark_failed(job, "worker_error", [move_setup.WORKER_ERROR_MESSAGE])
        return
    finish(job, "failed", error)
    if kind == ASSET_BULK_UPDATE:
        job.payload = None               # the parsed file is never read again


def cancel(job: ImportJob) -> None:
    """End a job as somebody asked (`cancel_requested`)."""
    finish(job, "cancelled")
    if job.kind == ASSET_BULK_UPDATE:
        job.payload = None               # the parsed file is never read again


def waited_too_long(job: ImportJob) -> bool:
    """Whether a job that was put back in the queue began its first run over
    GIVE_UP_HOURS ago (no worker ran, or the queue was long). It is too late
    to run it again, for the reason `recover_stale` gives. A job that was
    never started may have waited for any time."""
    first = (job.options or {}).get(FIRST_STARTED)
    return (first is not None and datetime.fromisoformat(first)
            < datetime.now(UTC) - timedelta(hours=GIVE_UP_HOURS))


async def claim_next(db: AsyncSession) -> ImportJob | None:
    """Claim the oldest queued job (SKIP LOCKED) and mark it running.
    Commits the claim so the row is visible as running immediately."""
    job = await db.scalar(
        select(ImportJob)
        .where(ImportJob.status == "queued")
        .order_by(ImportJob.created_at)
        .limit(1)
        .with_for_update(skip_locked=True))
    if job is None:
        return None
    now = datetime.now(UTC)
    job.status = "running"
    job.started_at = now
    job.progress_at = now
    await db.commit()
    return job


async def beat(sessionmaker, job_id: uuid.UUID) -> None:
    """Say that a worker is still on this job. Only a row that is still
    running is touched, in a session of its own that never waits: while the
    job's own transaction holds the row the beat is skipped, and so is the
    row by `recover_stale`."""
    async with sessionmaker() as db:
        free = await db.scalar(
            select(ImportJob.id)
            .where(ImportJob.id == job_id, ImportJob.status == "running")
            .with_for_update(skip_locked=True))
        if free is None:
            return
        await db.execute(update(ImportJob).where(ImportJob.id == job_id)
                         .values(progress_at=func.now()))
        await db.commit()


async def recover_stale(db: AsyncSession, *, now: datetime | None = None) -> RecoveredJobs:
    """Running jobs that have not been heard from (`progress_at`) for
    STALE_MINUTES lost their worker: they go back in the queue. A job silent
    for GIVE_UP_HOURS fails instead, and so does one that was already put
    back MAX_REQUEUES times (options.requeues): it may be the job that stops
    the worker, and every claim makes it look fresh again. One somebody asked
    to cancel is canceled, as its own worker would have done.

    A second run is not free of effects. A From-To import goes through every
    row of its sheet again and sets each asset on the move to the sheet's
    racks and other values (never its status). Minutes after the stop that is
    what the first run would have left behind; hours later people may have
    changed those values by hand, or imported a newer list, so the job is
    given up instead. That holds for a job that waited in the queue as well:
    the worker that claims it checks when its first run began
    (`waited_too_long`). (Bulk asset updates and move setups run in one
    transaction: a stopped one saved nothing.)

    Returns what the worker logs and tells the owners."""
    now = now or datetime.now(UTC)
    jobs = (await db.scalars(
        select(ImportJob)
        .where(ImportJob.status == "running",
               ImportJob.progress_at < now - timedelta(minutes=STALE_MINUTES))
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True))).all()
    recovered = RecoveredJobs()
    for job in jobs:
        if job.cancel_requested:
            cancel(job)
            recovered.cancelled.append(job.id)
            continue
        options = job.options or {}
        requeues = options.get(REQUEUES, 0)
        if (requeues >= MAX_REQUEUES
                or job.progress_at < now - timedelta(hours=GIVE_UP_HOURS)):
            fail(job, job.kind, INTERRUPTED)
            if job.kind == move_setup.KIND:
                # counts as touched now, or sweep_stale could delete the
                # draft before anyone sees it failed
                job.progress_at = now
            recovered.failed.append(GivenUpJob(job.id, job.kind, job.phase, job.created_by))
        else:
            first = options.get(FIRST_STARTED) or (job.started_at or now).isoformat()
            job.status = "queued"
            job.started_at = None
            # reassigned, never edited in place: JSONB has no mutation tracking
            job.options = {**options, REQUEUES: requeues + 1, FIRST_STARTED: first}
            recovered.requeued.append(job.id)
    await db.commit()
    return recovered


async def sweep_stale(db: AsyncSession, *, now: datetime | None = None) -> dict[str, int]:
    """Housekeeping for rows nobody will come back to:
    - Create-a-move-in-steps drafts still in preview/failed and untouched
      (progress_at, else created_at) for 24 hours — deleted;
    - move-setup file checks no live draft points at any more (replaced,
      skipped, or their draft is gone), unless the worker is still on one —
      deleted;
    - bulk asset update previews abandoned for 24 hours — cancelled, their
      parsed file dropped (error "expired")."""
    cutoff = (now or datetime.now(UTC)) - timedelta(hours=STALE_DRAFT_HOURS)
    touched = func.coalesce(ImportJob.progress_at, ImportJob.created_at)
    drafts = (await db.execute(
        delete(ImportJob).where(ImportJob.kind == "move_setup",
                                ImportJob.status.in_(("preview", "failed")),
                                touched < cutoff)
        .returning(ImportJob.id))).scalars().all()
    live = aliased(ImportJob)
    referenced = select(live.id).where(
        live.kind == "move_setup",
        live.payload["assets"]["check_job_id"].astext == cast(ImportJob.id, String))
    checks = (await db.execute(
        delete(ImportJob).where(ImportJob.kind == "move_assets",
                                ImportJob.initiative_id.is_(None),
                                ImportJob.options["move_setup_id"].astext.is_not(None),
                                ImportJob.status != "running",
                                ~referenced.exists())
        .returning(ImportJob.id))).scalars().all()
    previews = (await db.execute(
        update(ImportJob).where(ImportJob.kind == "asset_bulk_update",
                                ImportJob.status == "preview", touched < cutoff)
        .values(status="cancelled", error="expired", payload=None, finished_at=func.now())
        .returning(ImportJob.id))).scalars().all()
    await db.commit()
    return {"drafts": len(drafts), "checks": len(checks), "previews": len(previews)}
