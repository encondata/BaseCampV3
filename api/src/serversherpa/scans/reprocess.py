"""Reprocess scans: a developer-only replay of one move's last 24 hours of
device scans, oldest first, through the current status rules.

A job (`scan_reprocess_jobs`) is a dry run or an Apply. Both replay in one
session and one transaction: snapshot the touched assets (their row on the
move and the asset itself) and containers, run every eligible scan through
`apply_rules` in replay mode (no notifications, executions tagged with the
job), snapshot again, and build the review (`results`). A dry run then
rolls everything back and saves only the review; an Apply commits the
replay, the review and one audit entry together. Any failure rolls the
whole replay back and marks the job failed: an Apply is all or nothing.

The replay uses the stored match of each `ProcessedScan` (and the
`matched_on` its trace recorded); it never re-matches a scan and never
touches `Asset.last_seen_at`. Only scans from the 24 hours before the job
started are ever replayed.

A live scan never overwrites a newer status or location
(status_rules/recency.py); a replayed one does. The job runs oldest first
anyway, and its review names the hand edits it would overwrite. What a
replayed scan writes is still dated with that scan's own time."""

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import Select, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.db.models import (
    Asset, Container, ContainerAsset, InitiativeAsset, ProcessedScan,
    ScanReprocessJob, Site, StatusRuleExecution,
)
from serversherpa.services.audit import audit
from serversherpa.status_rules.engine import RuleExecutionError, apply_rules

logger = logging.getLogger("serversherpa.scans.reprocess")

WINDOW = timedelta(hours=24)
PROGRESS_EVERY = 100
STALE_ERROR = "The scan worker stopped before it finished"

# The pairs one `changed` entry reports, before -> after.
_PAIRS = ("move_status", "asset_status", "site", "location_detail",
          "source_verified", "destination_verified")


def eligible_scans_query(initiative_id: uuid.UUID, since: datetime) -> Select:
    """The device scans a job replays for move `initiative_id`: on the move,
    from a device (hand edits carry no raw scan), not off-move sightings,
    not archived, with a status, and no older than `since`; oldest first."""
    return (
        select(ProcessedScan)
        .where(ProcessedScan.initiative_id == initiative_id,
               ProcessedScan.raw_scan_id.is_not(None),
               ProcessedScan.off_move.is_(False),
               ProcessedScan.archived_at.is_(None),
               ProcessedScan.status.is_not(None),
               ProcessedScan.scanned_at >= since)
        .order_by(ProcessedScan.scanned_at, ProcessedScan.processed_at,
                  ProcessedScan.id))


async def _set_progress(maker, job_id: uuid.UUID, **fields) -> None:
    """Write progress on the job through its own short session, so the page
    can poll it while the replay's transaction is still open."""
    async with maker() as db:
        await db.execute(update(ScanReprocessJob)
                         .where(ScanReprocessJob.id == job_id)
                         .values(**fields))
        await db.commit()


async def _asset_states(db: AsyncSession, initiative_id: uuid.UUID,
                        asset_ids: set) -> dict:
    """asset id -> what the review compares: the asset's row on the move
    (None values when it has none) and the asset itself. Column reads, so
    they always come from the database, never from stale ORM objects."""
    if not asset_ids:
        return {}
    rows = await db.execute(
        select(Asset.id, Asset.name, Asset.serial_number, Asset.status,
               Site.name, Asset.location_detail, InitiativeAsset.status,
               InitiativeAsset.source_verified,
               InitiativeAsset.destination_verified)
        .outerjoin(Site, Site.id == Asset.site_id)
        .outerjoin(InitiativeAsset,
                   (InitiativeAsset.asset_id == Asset.id)
                   & (InitiativeAsset.initiative_id == initiative_id))
        .where(Asset.id.in_(asset_ids)))
    return {
        r[0]: {"name": r[1], "serial_number": r[2], "asset_status": r[3],
               "site": r[4], "location_detail": r[5], "move_status": r[6],
               "source_verified": r[7], "destination_verified": r[8]}
        for r in rows}


async def _container_states(db: AsyncSession, container_ids: set) -> dict:
    if not container_ids:
        return {}
    rows = await db.execute(
        select(Container.id, Container.status, Container.last_audit_at)
        .where(Container.id.in_(container_ids)))
    return {r[0]: (r[1], r[2]) for r in rows}


async def _replay(db: AsyncSession, maker, job_id: uuid.UUID,
                  initiative_id: uuid.UUID, since: datetime,
                  current: dict) -> dict:
    """Replay the move's eligible scans in `db` and return the review.
    Leaves the transaction open: the caller rolls back or commits.
    `current` holds the scan being replayed, for the failure message."""
    scans = list((await db.scalars(
        eligible_scans_query(initiative_id, since))).all())
    await _set_progress(maker, job_id, scans_total=len(scans), scans_done=0)

    asset_ids = {s.asset_id for s in scans if s.match_type == "asset"}
    container_ids = {s.container_id for s in scans
                     if s.match_type == "container"}
    if asset_ids:
        container_ids |= set((await db.scalars(
            select(ContainerAsset.container_id)
            .where(ContainerAsset.asset_id.in_(asset_ids)))).all())
    before = await _asset_states(db, initiative_id, asset_ids)
    containers_before = await _container_states(db, container_ids)

    last_replayed: dict = {}   # asset id -> its last replayed scan's time
    for done, scan in enumerate(scans, 1):
        current.update(id=scan.id, value=scan.scanned_value,
                       scanned_at=scan.scanned_at)
        await apply_rules(db, scan,
                          matched_on=(scan.match_trace or {}).get("matched_on"),
                          reprocess_job_id=job_id)
        if scan.match_type == "asset":
            last_replayed[scan.asset_id] = scan.scanned_at
        if done % PROGRESS_EVERY == 0:
            await _set_progress(maker, job_id, scans_done=done)
    current.clear()
    await db.flush()

    after = await _asset_states(db, initiative_id, asset_ids)
    containers_after = await _container_states(db, container_ids)

    executions = 0
    skipped: dict[str, int] = {}
    for applied in (await db.scalars(
            select(StatusRuleExecution.actions_applied)
            .where(StatusRuleExecution.reprocess_job_id == job_id))).all():
        executions += 1
        for entry in applied or ():
            if entry.get("applied") is False and entry.get("reason"):
                skipped[entry["reason"]] = skipped.get(entry["reason"], 0) + 1

    changed_ids = [a for a in asset_ids
                   if any(before[a][k] != after[a][k] for k in _PAIRS)]
    # A hand edit on the move later than the asset's last replayed scan:
    # the replay overwrites it.
    hand_edited: set = set()
    if changed_ids:
        rows = await db.execute(
            select(ProcessedScan.asset_id, func.max(ProcessedScan.scanned_at))
            .where(ProcessedScan.initiative_id == initiative_id,
                   ProcessedScan.raw_scan_id.is_(None),
                   ProcessedScan.asset_id.in_(changed_ids))
            .group_by(ProcessedScan.asset_id))
        hand_edited = {asset_id for asset_id, latest in rows
                       if latest > last_replayed[asset_id]}

    changed = [
        {"asset_id": str(a), "name": after[a]["name"],
         "serial_number": after[a]["serial_number"],
         **{k: [before[a][k], after[a][k]] for k in _PAIRS},
         "hand_edit_overwritten": a in hand_edited}
        for a in changed_ids]
    changed.sort(key=lambda c: ((c["name"] or "").casefold(), c["asset_id"]))

    return {
        "scans": len(scans),
        "assets_touched": len(asset_ids),
        "assets_changed": len(changed),
        "assets_unchanged": len(asset_ids) - len(changed),
        "hand_edits_overwritten": len(hand_edited),
        "containers_changed": sum(
            1 for c in container_ids
            if containers_before.get(c) != containers_after.get(c)),
        "executions": executions,
        "skipped": skipped,
        "changed": changed,
    }


def _error_text(exc: Exception, current: dict) -> str:
    if isinstance(exc, RuleExecutionError) and current:
        at = current["scanned_at"].astimezone(UTC).strftime("%Y-%m-%d %H:%M")
        cause = exc.__cause__ if exc.__cause__ is not None else exc
        return (f"Rule '{exc.rule_name}' failed on {current['value']} "
                f"at {at} UTC: {str(cause) or type(cause).__name__}")
    return str(exc) or type(exc).__name__


async def _mark_failed(maker, job_id: uuid.UUID, exc: Exception,
                       current: dict) -> None:
    text = _error_text(exc, current)[:2000]
    try:
        async with maker() as db:
            job = await db.get(ScanReprocessJob, job_id)
            if job is not None:
                job.status = "failed"
                job.error = text
                job.finished_at = datetime.now(UTC)
            if isinstance(exc, RuleExecutionError) and current:
                db.add(StatusRuleExecution(
                    rule_id=exc.rule_id, rule_name=exc.rule_name,
                    processed_scan_id=current["id"], conditions_met=True,
                    actions_applied=[], error=text, reprocess_job_id=job_id))
            await db.commit()
    except Exception:
        logger.exception("reprocess job %s: failed to record its failure",
                         job_id)


async def run_job(maker, job_id: uuid.UUID) -> None:
    """Run a job already marked running to `done` or `failed`. Never
    raises for a failed replay: the failure is recorded on the job."""
    async with maker() as db:
        job = await db.get(ScanReprocessJob, job_id)
        if job is None:
            return
        if job.started_at is None:
            job.started_at = datetime.now(UTC)
        job.status = "running"
        initiative_id, mode = job.initiative_id, job.mode
        created_by, started_at = job.created_by, job.started_at
        await db.commit()

    since = started_at - WINDOW
    current: dict = {}
    try:
        async with maker() as db:
            try:
                results = await _replay(db, maker, job_id, initiative_id,
                                        since, current)
                if mode == "dry_run":
                    await db.rollback()
                    async with maker() as save:
                        job = await save.get(ScanReprocessJob, job_id)
                        job.results = results
                        job.status = "done"
                        job.scans_done = results["scans"]
                        job.finished_at = datetime.now(UTC)
                        await save.commit()
                else:
                    # Lock the job row before writing its result. If it is no
                    # longer running (a worker that took the lock after this
                    # one lost it failed it as stale), keep nothing.
                    job = await db.scalar(
                        select(ScanReprocessJob)
                        .where(ScanReprocessJob.id == job_id)
                        .with_for_update()
                        .execution_options(populate_existing=True))
                    if job is None or job.status != "running":
                        await db.rollback()
                        logger.warning(
                            "reprocess job %s is no longer running; its "
                            "apply was rolled back", job_id)
                        return
                    job.results = results
                    job.status = "done"
                    job.scans_done = results["scans"]
                    job.finished_at = datetime.now(UTC)
                    audit(db, actor_id=created_by, entity_type="initiative",
                          entity_id=str(initiative_id),
                          action="scans_reprocess",
                          changes={"job_id": str(job_id),
                                   "scans": results["scans"],
                                   "assets_changed": results["assets_changed"]})
                    await db.commit()
            except BaseException:
                await db.rollback()
                raise
    except Exception as exc:
        logger.exception("reprocess job %s failed", job_id)
        await _mark_failed(maker, job_id, exc, current)


async def claim_next_job(maker) -> uuid.UUID | None:
    """Take the oldest queued job: mark it running and return its id."""
    async with maker() as db:
        job = await db.scalar(
            select(ScanReprocessJob)
            .where(ScanReprocessJob.status == "queued")
            .order_by(ScanReprocessJob.created_at, ScanReprocessJob.id)
            .limit(1)
            .with_for_update(skip_locked=True))
        if job is None:
            return None
        job.status = "running"
        job.started_at = datetime.now(UTC)
        job_id = job.id
        await db.commit()
        return job_id


async def fail_stale_jobs(maker) -> int:
    """Mark every running job failed: called when a worker starts, when no
    job can still be running. Returns how many it marked."""
    async with maker() as db:
        result = await db.execute(
            update(ScanReprocessJob)
            .where(ScanReprocessJob.status == "running")
            .values(status="failed", error=STALE_ERROR,
                    finished_at=datetime.now(UTC)))
        await db.commit()
        return result.rowcount
