"""The report worker loop (`serversherpa report-worker`) — a separate
process from the API. Claims queued report_runs, renders the result
through the module registry (usually a PDF; Site & Move Survey produces
an xlsx), uploads it, attaches it to the initiative when the run has one,
and writes an inbox row when asked. A bad run never kills the loop; a DB
blip on the claim is swallowed and logged once (same rule as the pause
check and the heartbeat: a DB blip must never kill the host process).

PDFs are printed in a child process (child_pdf.py, or the portal's own code
under Node), killed when the run times out: a render can't outlive its run,
and one that runs out of memory takes only itself down. If the worker itself
stops, any copy of it puts the run back in the queue within minutes, and
fails it once it has been tried three times (jobs.recover_stale).

Session discipline — the build gets its own session and nothing else
does. A build can poison its transaction (a bad query) or leave a
cancelled statement behind (the timeout), so once it has failed that
session is only ever rolled back, never reused. The terminal status is
written through a FRESH session, and the inbox row through another one
AFTER that status is committed. That ordering is what keeps a completed
report completed when the inbox is down, and what keeps a build's real
error from being overwritten by the PendingRollbackError of a session
someone tried to reuse. Both ways a run ends are written only while the run
is still this worker's (`_ours`): a worker that was away for so long that
another copy took the run over drops what it made (`_let_go`)."""

import asyncio
import logging
import time
import traceback
import uuid
from datetime import UTC, datetime
from pathlib import PurePosixPath

from sqlalchemy import exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.config import learning_on
from serversherpa.db.models import (
    Attachment, Initiative, Partner, Person, ReportDefinition, ReportRun,
)
from serversherpa.notifications.inbox import notify
from serversherpa.reports.container_label_renderer import ContainerLabelRendererUnavailable
from serversherpa.reports.jobs import claim_next, recover_stale
from serversherpa.reports.move_report.gather import InitiativeUnavailable
from serversherpa.reports.project_plan.gather import (
    PlanCalendarUnreadable, PrintRangeError, ProjectPlanUnavailable,
)
from serversherpa.reports.rack_renderer import RackRendererUnavailable
from serversherpa.reports.registry import get_module
from serversherpa.reports.site_move_survey.gather import SurveyGatherError
from serversherpa.reports.timesheet.gather import TimesheetTooLarge
from serversherpa.services.audit import audit
from serversherpa.services.storage import delete_object, loggable, put_object

logger = logging.getLogger("serversherpa.reports.worker")

RUN_TIMEOUT_SECONDS = 300.0
STALE_SWEEP_SECONDS = 60
ERROR_MAX = 2000
TRACEBACK_MAX = 20_000
# reports whose file stays on the run: their data is gated, Files are not
# (a project plan is project_plans:view data; Files need only attachments:view)
NOT_ATTACHED = ("timesheet", "learning_compliance", "project_plan")
LEARNING_REPORT = "learning_compliance"


class _LearningOff(Exception):
    """A Learning report's run while Learning is off: failed, never built."""


class _TakenOver(Exception):
    """The run is no longer this worker's: what it made is dropped."""


def _learning_is_off(run: ReportRun) -> bool:
    return run.report_type == LEARNING_REPORT and not learning_on()


def _finish(run: ReportRun, status: str, error: str | None = None) -> None:
    run.status = status
    run.error = error[:ERROR_MAX] if error else None
    run.finished_at = datetime.now(UTC)


def _traceback(exc: Exception) -> str:
    """The error's traceback for the log, at most TRACEBACK_MAX characters
    of it. The end is kept, where it says what went wrong, below a line that
    says how much is missing. A page nested a few hundred deep fails that
    many calls down in WeasyPrint, which is half a million characters."""
    text = "".join(traceback.format_exception(exc)).rstrip()
    if len(text) <= TRACEBACK_MAX:
        return text
    kept = text[-TRACEBACK_MAX:]
    kept = kept[kept.find("\n") + 1:]              # whole lines only
    return f"[the first {len(text) - len(kept):,} characters of the traceback are cut]\n{kept}"


async def _ours(db: AsyncSession, run_id: uuid.UUID, attempt: int) -> ReportRun | None:
    """The run, locked for the write that ends it, or None when it isn't
    this claim's any more: `recover_stale` took it for abandoned, so it was
    failed, is queued, or has been claimed again (`attempts` is the claim's
    number). The newer state stands."""
    return await db.scalar(
        select(ReportRun).where(ReportRun.id == run_id, ReportRun.status == "running",
                                ReportRun.attempts == attempt).with_for_update())


async def _let_go(sessionmaker, run_id: uuid.UUID, attempt: int, key: str | None) -> str:
    """How a run ended that `_ours` didn't find, and what is left to do.

    "completed": by this very try. Its commit went through and only the
    reply was lost, so it is a success like any other.

    "taken over": what this try made is dropped, and its file (`key`, None
    when it is not known to have one) is deleted. Best effort: a failed
    delete is only logged, and nothing is deleted while the run or an
    attachment points at the file, or when that can't be read."""
    in_use = True
    try:
        async with sessionmaker() as db:
            row = await db.get(ReportRun, run_id)
            if (row is not None and row.status == "completed" and row.attempts == attempt
                    and key in (None, row.storage_key)):
                logger.info("run %s was completed by this try after all", run_id)
                return "completed"
            in_use = await db.scalar(select(or_(
                exists().where(ReportRun.storage_key == key),
                exists().where(Attachment.storage_key == key))))
    except Exception:
        logger.warning("could not check how run %s ended", run_id, exc_info=True)
    logger.warning("run %s is not this worker's any more (try %d): taken over by another copy, "
                   "or deleted. Its result is dropped", run_id, attempt)
    if key is not None and not in_use:
        try:
            await delete_object(key)
        except Exception as exc:
            logger.warning("could not delete %s, the dropped file of run %s: %s",
                           key, run_id, loggable(exc))
    return "taken over"


async def _notify(db: AsyncSession, run: ReportRun, definition_name: str,
                  initiative_name: str) -> None:
    await db.refresh(run, ["notify"])          # a "notify me" click mid-run counts
    if not run.notify:
        return
    link = f"/reports?tab=history&run={run.id}"
    payload = {"run_id": str(run.id)}
    if run.status == "completed":
        await notify(db, run.requested_by, "report_ready", f"{definition_name} is ready",
                     body=initiative_name, link=link, payload=payload)
    else:
        await notify(db, run.requested_by, "report_failed", f"{definition_name} failed",
                     body=run.error or "unknown error", link=link, payload=payload)


async def _timesheet_inbox_body(db: AsyncSession, run: ReportRun,
                                initiative: Initiative | None) -> str:
    """The inbox body: "{from} to {to}", then " · person" and " · job" when
    the run is filtered by either. A date-less run (never validated) shows
    "?" for the missing one."""
    opts = run.options or {}
    body = f"{opts.get('from', '?')} to {opts.get('to', '?')}"
    raw_person = opts.get("person_id")
    if raw_person:
        try:
            person = await db.get(Person, uuid.UUID(str(raw_person)))
        except ValueError:
            person = None
        if person is not None:
            body += f" · {person.display_name}"
    if initiative is not None:
        body += f" · {initiative.name}"
    return body


async def process_run(db: AsyncSession, run: ReportRun, *, sessionmaker,
                      renderer=None) -> str:
    """Run one claimed (status='running') run to a terminal status, and
    return it ("taken over" when another worker has the run by then: what
    this one made is dropped). `db` is the BUILD session and is never used once
    the build has failed (see the module docstring)."""
    run_id, attempt = run.id, run.attempts
    definition = await db.get(ReportDefinition, run.definition_id)
    initiative = await db.get(Initiative, run.initiative_id) if run.initiative_id else None
    definition_name = definition.name if definition else run.report_type
    initiative_name = initiative.name if initiative else ("—" if run.initiative_id is None else "?")
    if run.initiative_id is None and run.report_type == "site_move_survey":
        # A standalone survey (partner + manually chosen sites, no
        # initiative) has no initiative name to show in the "report_ready"
        # inbox row — the partner is the closest equivalent, and beats a
        # bare "—" for a requester juggling several partners' surveys.
        raw_partner_id = (run.options or {}).get("partner_id")
        partner = None
        if raw_partner_id:
            try:
                partner = await db.get(Partner, uuid.UUID(str(raw_partner_id)))
            except ValueError:
                partner = None
        if partner is not None:
            initiative_name = partner.name
    if run.report_type == "timesheet":
        initiative_name = await _timesheet_inbox_body(db, run, initiative)
    elif run.report_type == "learning_compliance" and initiative is None:
        initiative_name = "All initiatives"
    # Learning off (switched without the strip): its report is never built
    # and nobody hears about it
    learning_off = _learning_is_off(run)
    error: str | None = None
    key: str | None = None                  # set once there may be a file
    try:
        if learning_off:
            raise _LearningOff
        module = get_module(run.report_type)
        kwargs = {"renderer": renderer} if renderer is not None else {}
        result = await asyncio.wait_for(module.build(db, run, **kwargs), RUN_TIMEOUT_SECONDS)
        ext = PurePosixPath(result.filename).suffix or ".bin"
        # the try is in the key: a late one never touches a newer one's file
        key = f"reports/{run.initiative_id or 'standalone'}/{run_id}-{attempt}{ext}"
        await put_object(key, result.content, result.content_type)
        if await _ours(db, run_id, attempt) is None:
            raise _TakenOver
        if run.initiative_id is not None and run.report_type not in NOT_ATTACHED:
            # no initiative to attach to when the survey was generated for
            # a partner + manually-chosen sites — see the module docstring.
            # A timesheet is never attached: Files are readable with
            # attachments:view, which would expose hours to people without
            # time:view. Its file lives only on the run (History download).
            # The learning compliance report is the same: who signed what
            # is for learning managers, not for everyone who can read Files.
            # Report files may hold internal data, so they
            # start staff-only (`internal`); staff can switch one to
            # Everyone in the Notes & files panel.
            attachment = Attachment(
                entity_type="initiative", entity_id=run.initiative_id, kind="document",
                storage_key=key, filename=result.filename, content_type=result.content_type,
                size_bytes=len(result.content), uploaded_by=run.requested_by,
                visibility="internal")
            db.add(attachment)
            await db.flush()
            # same audit row a manual upload writes (routes/attachments.py), so
            # the initiative's Files history reads the same either way
            audit(db, actor_id=run.requested_by, entity_type="initiative",
                  entity_id=str(run.initiative_id), action="attachment.add",
                  changes={"filename": {"from": None, "to": result.filename}})
            run.attachment_id = attachment.id
        run.storage_key = key
        run.filename = result.filename
        run.size_bytes = len(result.content)
        _finish(run, "completed")
        await db.commit()                   # a failure here is a failed run too
    except _LearningOff:
        error = "learning_off"
    except _TakenOver:
        error = "taken over"                # never stored: see below
    except InitiativeUnavailable:
        error = "initiative_unavailable"
    except (SurveyGatherError, TimesheetTooLarge, ProjectPlanUnavailable,
            PlanCalendarUnreadable, PrintRangeError) as exc:
        error = exc.code
    except RackRendererUnavailable as exc:
        error = f"rack renderer unavailable: {exc}"
    except ContainerLabelRendererUnavailable as exc:
        error = f"container label renderer unavailable: {exc}"
    except TimeoutError:
        error = f"timed out after {RUN_TIMEOUT_SECONDS:g}s"
    except Exception as exc:                                    # run must terminate
        logger.error("run %s failed: %s\n%s", run_id, str(exc)[:ERROR_MAX], _traceback(exc))
        error = f"{type(exc).__name__}: {exc}"

    status = "completed" if error is None else "failed"
    if error is not None:
        try:
            await db.rollback()             # the ONLY thing the build session
        except Exception:                   # is still good for — and even this
            logger.warning("could not roll back the build session for run %s",
                           run_id, exc_info=True)
        async with sessionmaker() as fin:   # terminal state through a fresh one
            row = await _ours(fin, run_id, attempt)
            if row is not None:
                _finish(row, "failed", error)
                await fin.commit()
        if row is None:
            status = await _let_go(sessionmaker, run_id, attempt, key)
            if status != "completed":
                return status
    if learning_off:
        return status
    try:                                    # best-effort, and always last
        async with sessionmaker() as nb:
            row = await nb.get(ReportRun, run_id)
            if row is not None:
                await _notify(nb, row, definition_name, initiative_name)
                await nb.commit()
    except Exception:
        logger.warning("could not write the inbox row for run %s", run_id, exc_info=True)
    return status


async def run_once(sessionmaker, *, renderer=None) -> bool:
    """Claim and process at most one run. False when the queue is empty."""
    from serversherpa.system.db_logging import install
    install("report-worker")

    async with sessionmaker() as db:
        run = await claim_next(db)
        if run is None:
            return False
        run_id, attempt = run.id, run.attempts
        logger.info("claimed run %s (%s, try %d)", run_id, run.report_type, attempt)
        try:
            status = await process_run(db, run, sessionmaker=sessionmaker,
                                       renderer=renderer)
        except Exception as exc:            # last resort: process_run owns its
            logger.exception("run %s crashed in worker: %s", run_id, exc)
            try:
                await db.rollback()
            except Exception:
                logger.warning("could not roll back the build session for run %s",
                               run_id, exc_info=True)
            async with sessionmaker() as fin:
                row = await _ours(fin, run_id, attempt)
                if row is not None:
                    _finish(row, "failed", f"worker_error: {exc}")
                    await fin.commit()
            status = ("failed" if row is not None
                      else await _let_go(sessionmaker, run_id, attempt, None))
        logger.info("run %s finished status=%s", run_id, status)
        return True


async def _tell_who_asked(maker, run_id: uuid.UUID) -> None:
    """The inbox row of a run that was given up on, as for any failed run."""
    try:
        async with maker() as nb:
            row = await nb.get(ReportRun, run_id)
            if row is None or _learning_is_off(row):
                return
            definition = await nb.get(ReportDefinition, row.definition_id)
            await _notify(nb, row, definition.name if definition else row.report_type, "")
            await nb.commit()
    except Exception:
        logger.warning("could not write the inbox row for run %s", run_id, exc_info=True)


async def _sweep_stale(maker, state: dict) -> None:
    """Re-queue the runs a dead worker left 'running', and fail those that
    have had all their tries. A DB blip must never kill the loop: log once
    per outage, same rule as the claim and pause checks."""
    try:
        async with maker() as db:
            recovered = await recover_stale(db)
        state["failed"] = False
    except Exception:
        if not state["failed"]:
            logger.warning("could not re-queue stale runs — retrying", exc_info=True)
        state["failed"] = True
        return
    if recovered.requeued:
        logger.info("re-queued stale run(s) %s", ", ".join(map(str, recovered.requeued)))
    for run_id in recovered.failed:
        logger.warning("run %s stopped its worker too often: failed, not re-queued", run_id)
        await _tell_who_asked(maker, run_id)


async def run_forever(poll_seconds: float = 2.0) -> None:
    from serversherpa.db.engine import get_sessionmaker
    from serversherpa.system.admin_config import poll_workers_paused
    from serversherpa.system.db_logging import install
    from serversherpa.system.registry import start_heartbeat

    install("report-worker")
    pause_state = {"paused": False}
    check_state: dict = {}
    claim_state = {"failed": False}
    sweep_state = {"failed": False}
    heartbeat = start_heartbeat("report-worker", "worker", meta_fn=lambda: dict(pause_state))
    maker = get_sessionmaker()
    try:
        await _sweep_stale(maker, sweep_state)          # startup sweep
        swept_at = time.monotonic()
        logger.info("report worker online — watching the queue")
        while True:
            if await poll_workers_paused(maker, check_state):
                if not pause_state["paused"]:
                    logger.info("paused by read-only maintenance mode")
                pause_state["paused"] = True
                await asyncio.sleep(poll_seconds)
                continue
            if pause_state["paused"]:
                logger.info("resumed")
            pause_state["paused"] = False
            # a worker that died mid-run leaves its row 'running' forever
            # unless somebody sweeps: at startup is not enough for a process
            # that then stays up for weeks.
            if time.monotonic() - swept_at >= STALE_SWEEP_SECONDS:
                swept_at = time.monotonic()
                await _sweep_stale(maker, sweep_state)
            try:
                worked = await run_once(maker)
                claim_state["failed"] = False
            except Exception:
                if not claim_state["failed"]:
                    logger.warning("could not poll the report queue — retrying", exc_info=True)
                claim_state["failed"] = True
                worked = False
            if not worked:
                await asyncio.sleep(poll_seconds)
    finally:
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)
