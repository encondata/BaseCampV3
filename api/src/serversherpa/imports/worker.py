"""The import worker loop — a separate process from the API
(`serversherpa import-worker`). Claims queued import_jobs rows and runs
the pipeline; the API process never parses files or writes import rows.
Three kinds share the queue: `move_assets` (a roster file, below),
`asset_bulk_update` (parsed rows in `payload`, applied by
assets/bulk_update.apply_job in one transaction) and `move_setup` (a
Create-a-move-in-steps draft in `payload`, created by
imports/move_setup.apply_job in one transaction). Every minute the loop
also picks up jobs whose worker stopped (jobs.recover_stale), and every hour
it sweeps stale drafts, their orphaned file checks, and abandoned bulk asset
update previews (jobs.sweep_stale).

When a job that writes data ends, the person who committed it and the uploader (when that's
someone else) are told (imports/notices.py). That happens last, in a session of its own, after
the job's final state is committed, so a notice that cannot be written never changes how the
job ended. A worker that stalls past `recover_stale`'s window while another finishes the same
job can notify twice.

Shutdown story: no signal handling on purpose. A From-To import commits
every BATCH_SIZE rows, so killing the worker mid-job loses at most one
uncommitted batch; the other two kinds run in one transaction and lose
everything they had done. The job sits 'running' with nobody beating for it
(`_beating`), and within minutes any worker's `recover_stale` puts it back in
the queue, to run again from the first row. That second run writes the rows
the first one saved once more: same serials (`_settle_serials`), and each
status back to `loaded_in_system`. A job found, or claimed again, only hours
later is failed instead, because by then its assets have moved on, and so is
one that has stopped more than `MAX_REQUEUES` times. One somebody asked to
cancel is canceled."""

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.assets.bulk_update import KIND as ASSET_BULK_UPDATE
from serversherpa.assets.bulk_update import apply_job
from serversherpa.db.engine import get_sessionmaker
from serversherpa.db.models import ImportJob, Initiative
from serversherpa.imports import crate_estimate, move_setup
from serversherpa.imports.job_options import GENERATED_SERIALS
from serversherpa.imports.jobs import (
    BEAT_SECONDS,
    INTERRUPTED,
    RECOVER_SECONDS,
    beat,
    cancel,
    claim_next,
    fail,
    finish,
    recover_stale,
    sweep_stale,
    waited_too_long,
)
from serversherpa.imports.move_assets import assign_generated_serials, parse_row, run_import
from serversherpa.imports.notices import JobDone, count_left_out, notify_job_done, writes_data
from serversherpa.imports.parsing import ImportFileError, parse_upload
from serversherpa.services.storage import get_object

logger = logging.getLogger("serversherpa.imports.worker")

SWEEP_SECONDS = 3600


async def _process_asset_bulk_update(db: AsyncSession, job: ImportJob) -> None:
    """Apply a bulk asset update. Its transaction stays open for the whole
    file, so progress goes through a second, short-lived session that
    commits at once — the page polling the job sees it immediately."""
    job_id = job.id
    job.total_rows = len(job.payload or [])
    job.processed_rows = 0
    job.progress_at = datetime.now(UTC)
    await db.commit()

    async def _progress(processed: int) -> None:
        async with get_sessionmaker()() as side:
            await side.execute(
                update(ImportJob).where(ImportJob.id == job_id)
                .values(processed_rows=processed, progress_at=func.now()))
            await side.commit()

    await apply_job(db, job, progress=_progress)
    await db.commit()


async def _process_move_setup(db: AsyncSession, job: ImportJob) -> None:
    """Create a move from a queued Create-a-move-in-steps draft. The create
    runs in one transaction (move_setup.apply_job); progress goes through a
    second, short-lived session, exactly like the bulk asset update."""
    job_id = job.id
    try:
        plan = await move_setup.prepare(db, job)
    except move_setup.SetupFailed as exc:
        move_setup.mark_failed(job, exc.code, exc.reasons)
        await db.commit()
        return
    job.total_rows = plan.total
    job.processed_rows = 0
    job.progress_at = datetime.now(UTC)
    await db.commit()

    async def _progress(processed: int) -> None:
        async with get_sessionmaker()() as side:
            await side.execute(
                update(ImportJob).where(ImportJob.id == job_id)
                .values(processed_rows=processed, progress_at=func.now()))
            await side.commit()

    await move_setup.apply_job(db, job, plan, progress=_progress)
    await db.commit()


def _as_uuid(raw: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(raw)) if raw else None
    except ValueError:
        return None


async def _draft_client(db: AsyncSession, opts: dict) -> uuid.UUID | None:
    """The client picked on a Create-a-move-in-steps draft, for its asset
    check job (options.move_setup_id); None when there is none."""
    try:
        draft_id = uuid.UUID(str(opts.get("move_setup_id")))
    except ValueError:
        return None
    draft = await db.get(ImportJob, draft_id)
    if draft is None or draft.kind != move_setup.KIND:
        return None
    raw = ((draft.payload or {}).get("move") or {}).get("client_id")
    try:
        return uuid.UUID(str(raw)) if raw else None
    except ValueError:
        return None


async def _settle_serials(db: AsyncSession, job: ImportJob, rows: list[dict], *,
                          reuse_by_name: bool) -> None:
    """Give the rows that came without a serial theirs, and store them on the
    job (options.generated_serials) before the first row is written. If this
    run is cut short, the next one uses the same serials and finds the assets
    already saved, instead of making second copies of them."""
    blank = [r for r in rows if r.get("serial_generated")]
    if not blank:
        return
    opts = job.options or {}
    await assign_generated_serials(db, rows, initiative_id=job.initiative_id,
                                   reuse_by_name=reuse_by_name,
                                   stored=opts.get(GENERATED_SERIALS))
    # reassigned, never edited in place: JSONB has no mutation tracking
    job.options = {**opts, GENERATED_SERIALS:
                   {str(r["row"]): r["serial_number"] for r in blank}}
    job.progress_at = datetime.now(UTC)
    await db.commit()


async def process_job(db: AsyncSession, job: ImportJob) -> None:
    """Run one claimed (status='running') job to a terminal status."""
    if job.cancel_requested:
        cancel(job)
        await db.commit()
        return
    if waited_too_long(job):
        logger.warning("interrupted job %s was failed, not restarted", job.id)
        fail(job, job.kind, INTERRUPTED)
        await db.commit()
        return
    if job.kind == ASSET_BULK_UPDATE:
        await _process_asset_bulk_update(db, job)
        return
    if job.kind == move_setup.KIND:
        await _process_move_setup(db, job)
        return
    try:
        content = await get_object(job.file_key)
    except Exception:
        finish(job, "failed", "file_unreadable")
        await db.commit()
        return
    try:
        numbered = parse_upload(job.filename, content)
    except ImportFileError as exc:
        finish(job, "failed", exc.code)
        await db.commit()
        return

    opts = job.options or {}
    parsed = [parse_row(n, canonical, raw,
                        generate_serials=bool(opts.get("generate_serials")))
              for n, canonical, raw in numbered]

    only_rows = set(opts.get("only_rows") or [])
    if only_rows:
        parsed = [r for r in parsed if r["row"] in only_rows]
    job.total_rows = len(parsed)

    async def _progress(processed: int, created: int, updated: int,
                        errors: int) -> None:
        job.processed_rows = processed
        job.created_count = created
        job.updated_count = updated
        job.error_count = errors
        job.progress_at = datetime.now(UTC)
        # the pipeline commits right after each progress call

    async def _cancelled() -> bool:
        await db.refresh(job, ["cancel_requested"])
        return job.cancel_requested

    write = job.phase == "commit"
    if write and job.initiative_id is not None and "check_client_id" in opts:
        # the commit route checked this too; the move may have changed hands
        # while the job sat in the queue. Nothing is written.
        move_client = await db.scalar(
            select(Initiative.client_id).where(Initiative.id == job.initiative_id))
        if opts["check_client_id"] != (str(move_client) if move_client else None):
            finish(job, "failed", "check_stale_client")
            await db.commit()
            return
    if job.initiative_id is not None:
        check_client = None            # run_import reads the move's client
    elif "client_id" in opts:
        # a wizard check: the client stamped when it was queued (the draft's
        # client may have changed since; that makes the check stale)
        check_client = _as_uuid(opts["client_id"])
    else:
        check_client = await _draft_client(db, opts)
    # a review-rows reprocess only sees a subset of the file; its rows were
    # already headed for a new asset, so never reuse by name
    reuse_by_name = not only_rows
    if write:
        await _settle_serials(db, job, parsed, reuse_by_name=reuse_by_name)
    result = await run_import(
        db, initiative_id=job.initiative_id, added_by=job.created_by,
        rows=parsed,
        client_choices=opts.get("client_choices"),
        client_id=check_client,
        job_id=job.id,
        # the audit names whoever committed; the uploader still adds the rows
        audit_actor=job.committed_by or job.created_by,
        make_model_mode=str(opts.get("make_model_mode") or "fuzzy"),
        write=write,
        reuse_by_name=reuse_by_name,
        source_label=f"import-job {job.id} ({job.filename})",
        progress=_progress if write else None,
        is_cancelled=_cancelled if write else None)

    summary = result["summary"]
    job.processed_rows = summary["processed_rows"]
    job.created_count = summary["created"]
    job.updated_count = summary["updated"]
    job.error_count = summary["errors"]
    results = {"summary": summary, "details": result["details"]}
    if job.initiative_id is None and not write and not result["cancelled"]:
        # a Create-a-move-in-steps check: the Crates step starts from this.
        # Worked out before job.results is set: its query autoflushes, and
        # JSONB edited in place after a flush is never written.
        results["crate_estimate"] = await crate_estimate.estimate(db, result["details"])
    job.results = results
    job.progress_at = datetime.now(UTC)
    finish(job, "cancelled" if result["cancelled"] else "completed")
    await db.commit()


async def _tell_the_owner(sessionmaker, job_id: uuid.UUID, kind: str, phase: str,
                          created_by: uuid.UUID | None) -> None:
    """Best-effort, and always last: tell the people behind the job (whoever committed it, and
    the uploader when that's someone else) how it ended. The job's final state is already
    committed, so a failure here only costs the notice. It is logged once, by the class of the
    error and where it happened, never its text (a database error can carry values), and the
    worker carries on.

    A validate pass has nothing to say and costs no session and no read; notify_job_done makes
    the same check. Any other job opens a session, because who committed it is read back with
    its final state: `recipients` decides there is nobody to tell (a job nobody started or
    committed)."""
    if not writes_data(kind, phase):
        return
    try:
        async with sessionmaker() as nb:
            final = (await nb.execute(
                select(ImportJob.status, ImportJob.initiative_id, ImportJob.committed_by,
                       ImportJob.results["summary"])
                .where(ImportJob.id == job_id))).first()
            if final is None:              # a move's jobs go with the move
                return
            # a move setup knows its move only at the end
            status, initiative_id, committed_by, summary = final
            await notify_job_done(nb, JobDone(
                job_id=job_id, kind=kind, phase=phase, status=status, created_by=created_by,
                initiative_id=initiative_id, committed_by=committed_by,
                rows_left_out=count_left_out(summary)))
            await nb.commit()
    except Exception as exc:  # the notice must never stop the worker
        # the traceback without the exception: the class is in the message, and its text can
        # echo values (a database error carries the row it choked on)
        logger.warning("could not tell the owner how job %s ended (%s)",
                       job_id, type(exc).__name__,
                       exc_info=(type(exc), None, exc.__traceback__))


@contextlib.asynccontextmanager
async def _beating(sessionmaker, job_id: uuid.UUID) -> AsyncIterator[None]:
    """Beat for the job every BEAT_SECONDS until the block ends, so no
    worker's sweep takes it for abandoned however long it goes without
    progress of its own. A beat that fails costs the job nothing."""
    async def _keep_beating() -> None:
        while True:
            await asyncio.sleep(BEAT_SECONDS)
            try:
                await beat(sessionmaker, job_id)
            except Exception:
                logger.warning("could not beat for job %s", job_id, exc_info=True)

    task = asyncio.create_task(_keep_beating())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def run_once(sessionmaker) -> bool:
    """Claim and process at most one job. False when the queue is empty."""
    from serversherpa.system.db_logging import install
    install("import-worker")

    async with sessionmaker() as db:
        job = await claim_next(db)
        if job is None:
            return False
        # read now: a rollback below expires the row
        job_id, kind, phase, created_by = job.id, job.kind, job.phase, job.created_by
        logger.info("claimed job %s (%s phase=%s)",
                    job_id, job.filename, phase)
        async with _beating(sessionmaker, job_id):
            try:
                await process_job(db, job)
            except Exception as exc:                       # job must terminate
                logger.exception("job %s failed in worker: %s", job_id, exc)
                await db.rollback()
                fail(job, kind, f"worker_error: {exc}")
                await db.commit()
        logger.info("job %s finished status=%s rows=%s",
                    job_id, job.status, job.processed_rows)
        await _tell_the_owner(sessionmaker, job_id, kind, phase, created_by)
        return True


async def _recover(maker, state: dict) -> None:
    """One recover_stale pass, then tell the owners of the jobs it gave up
    on. A failure (a DB blip) never stops the loop: it is logged once per
    outage, and the next pass tries again."""
    try:
        async with maker() as db:
            recovered = await recover_stale(db)
        state["failed"] = False
    except Exception:
        if not state["failed"]:
            logger.warning("could not look for interrupted jobs; retrying every minute",
                           exc_info=True)
        state["failed"] = True
        return
    if recovered.requeued:
        logger.info("re-queued interrupted job(s) %s", ", ".join(map(str, recovered.requeued)))
    if recovered.cancelled:
        logger.info("canceled interrupted job(s) %s", ", ".join(map(str, recovered.cancelled)))
    for job in recovered.failed:
        logger.warning("interrupted job %s was failed, not restarted", job.id)
        await _tell_the_owner(maker, job.id, job.kind, job.phase, job.created_by)


async def _sweep(maker) -> None:
    """One sweep_stale pass that can never stop the loop: a failure (a DB
    blip) is logged and rolled back, and the next hour's pass tries again."""
    try:
        async with maker() as db:
            try:
                swept = await sweep_stale(db)
            except Exception:
                await db.rollback()
                raise
    except Exception:
        logger.exception("sweep of stale drafts and previews failed; retrying in an hour")
        return
    if any(swept.values()):
        logger.info("swept %d draft(s), %d check(s), %d preview(s)",
                    swept["drafts"], swept["checks"], swept["previews"])


async def run_forever(poll_seconds: float = 2.0) -> None:
    from serversherpa.db.engine import get_sessionmaker
    from serversherpa.system.admin_config import poll_workers_paused
    from serversherpa.system.db_logging import install
    from serversherpa.system.registry import start_heartbeat

    install("import-worker")
    pause_state = {"paused": False}
    check_state = {}
    recover_state = {"failed": False}
    claim_state = {"failed": False}
    heartbeat = start_heartbeat("import-worker", "worker",
                                meta_fn=lambda: dict(pause_state))

    maker = get_sessionmaker()
    try:
        logger.info("watching the queue")
        # the first pass of the loop is the start-up sweep of both
        last_recover, last_sweep = -RECOVER_SECONDS, -SWEEP_SECONDS
        while True:
            # read-only mode's "also pause background services": idle (still
            # heart-beating as paused) until the flag clears — no work lost
            if await poll_workers_paused(maker, check_state):
                if not pause_state["paused"]:
                    logger.info("paused by read-only maintenance mode")
                pause_state["paused"] = True
                await asyncio.sleep(poll_seconds)
                continue
            if pause_state["paused"]:
                logger.info("resumed")
            pause_state["paused"] = False
            if time.monotonic() - last_recover >= RECOVER_SECONDS:
                last_recover = time.monotonic()
                await _recover(maker, recover_state)
            if time.monotonic() - last_sweep >= SWEEP_SECONDS:
                await _sweep(maker)
                last_sweep = time.monotonic()      # even after a failure: retry next hour
            # a database outage must not end the process. A job it hit partway
            # still says "running": the sweep above finds it later
            try:
                worked = await run_once(maker)
                claim_state["failed"] = False
            except Exception:
                if not claim_state["failed"]:
                    logger.warning("could not poll the import queue; retrying", exc_info=True)
                claim_state["failed"] = True
                worked = False
            if not worked:
                await asyncio.sleep(poll_seconds)
    finally:
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)
