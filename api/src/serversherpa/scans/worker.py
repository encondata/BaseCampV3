"""The scan-matching worker loop (`serversherpa scan-matching-worker`).
One transaction per scan: match → insert processed row → apply status
rules → delete the raw row. Errors roll back the whole scan (raw row
intact — no V2-style silent loss); a follow-up transaction stamps
match_attempted_at and logs an error execution so the slow sweep
retries it. No signal handlers, matching the import worker: safety is
per-scan commits + idempotent re-runs.

A kiosk that never heard back sends a scan again. While the raw row is
still there the insert drops it; after the match it is gone, so a scan
whose `client_scan_id` is already on a processed scan is deleted here,
before matching, and runs no rule ("duplicate"). The unique index on
processed_scans (migration 0137) is the backstop, for a scan another worker
is processing at this moment: it fails here with nothing written, stays a
raw row with an error execution, and the slow sweep, up to 15 minutes later,
finds it on the processed scan and drops it.

Scans run in the order they arrive, not the order they were taken: a kiosk
that was offline sends them late. The rules get the time each one was
received (`created_at`) and refuse to overwrite a newer status or location
with an older scan's (status_rules/recency.py).

Every attempt saves the matcher's trace (scans/matching.py trace_record)
on the scan: on the raw row when it doesn't match or a rule fails, on the
processed row when it matches (migration 0125).

Lanes: one pass runs up to `lane_count()` scans at once. Status rules read
an asset's (and its container's) current status before changing it, so
`plan_groups` first works out what each scan touches and puts scans that
share an asset, container or person in one group; a group runs one scan
at a time in raw id order, groups run side by side. The result is the
same as running the batch one scan at a time in arrival order.

Reprocess jobs (scans/reprocess.py, the developer tool that replays a
move's last 24 hours of scans) run here too, between batches: the worker
holding the lock claims one queued job per loop and runs it to the end
before the next pass. Standby and paused workers claim none. Each time the
worker takes the lock it first fails any job still marked running, since
the only worker that could have been running it is gone."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update

from serversherpa.config import get_settings
from serversherpa.db.models import (
    Asset, ContainerAsset, ProcessedScan, RawScan, ScanReprocessJob,
    StatusRuleExecution,
)
from serversherpa.scans import active, reprocess
from serversherpa.scans.matching import Match, match_scan, trace_record
from serversherpa.scans.wake import WakeListener
from serversherpa.status_rules.engine import RuleExecutionError, apply_rules

logger = logging.getLogger("serversherpa.scans.worker")


async def _fail_job_left_running(maker, job_id, exc: Exception) -> None:
    """Best effort, after `run_job` raised: mark the job failed if it is
    still running, so its move isn't blocked until the worker restarts."""
    text = (f"The scan worker couldn't finish the job: "
            f"{str(exc) or type(exc).__name__}")[:2000]
    try:
        async with maker() as db:
            await db.execute(
                update(ScanReprocessJob)
                .where(ScanReprocessJob.id == job_id,
                       ScanReprocessJob.status == "running")
                .values(status="failed", error=text,
                        finished_at=datetime.now(UTC)))
            await db.commit()
    except Exception:
        logger.exception("reprocess job %s: could not mark it failed", job_id)

FRESH_LIMIT = 200   # first-attempt rows claimed per pass
BATCH_LIMIT = 50    # retry-sweep rows claimed per pass
RATE_LOG_SECONDS = 30   # at most one rate line this often
RETRY_SWEEP_SECONDS = 900   # unmatched rows re-tried every 15 min
# Wall-clock time of the last sweep pass. Doubles as both the cadence
# gate (has RETRY_SWEEP_SECONDS elapsed since we last swept?) and the
# eligibility cutoff for the NEXT pass, so a row this worker just
# stamped during the current pass can't be picked back up by the very
# next call — recomputing the cutoff as "now - RETRY_SWEEP_SECONDS" on
# every triggered sweep would collapse to "now" whenever
# RETRY_SWEEP_SECONDS is small (e.g. 0 in tests), immediately
# resweeping rows this same process just stamped.
_last_sweep: datetime | None = None

# Scans run_once has handled since run_forever last logged the rate.
_handled = 0

_COPY_FIELDS = ("scanned_value", "scan_type", "status", "scanned_at",
                "device_id", "operator_id", "site_id", "location_detail",
                "source", "off_move", "kiosk_asset_id", "client_scan_id",
                "scan_status", "initiative_id")


async def _stamp_error(maker, raw_id: int, err: Exception,
                       trace: dict | None = None) -> None:
    """The scan's transaction rolled back: stamp the attempt, keep the
    trace the matcher got as far as (outcome "error", with the message),
    and log an error execution."""
    rule_id = getattr(err, "rule_id", None)
    rule_name = getattr(err, "rule_name", None)
    try:
        async with maker() as db:
            raw = await db.get(RawScan, raw_id)
            if raw is not None:
                raw.match_attempted_at = datetime.now(UTC)
                raw.match_trace = {
                    **(trace or {"attempted_at": raw.match_attempted_at.isoformat(),
                                 "value": raw.scanned_value}),
                    **({"matched": trace["outcome"] == "matched"} if trace else {}),
                    "outcome": "error", "error": str(err)[:2000],
                    "reason": ("A status rule failed after the match; the scan "
                               "stays raw and is retried" if rule_id is not None
                               else "Processing failed; the scan stays raw and "
                                    "is retried")}
            db.add(StatusRuleExecution(
                rule_id=rule_id, rule_name=rule_name or "(scan processing)",
                processed_scan_id=None, conditions_met=rule_id is not None,
                actions_applied=[], error=str(err)[:2000]))
            await db.commit()
    except Exception:
        logger.exception("failed to record error for raw scan %s", raw_id)


async def process_raw_scan(maker, raw_id: int) -> str:
    trace: dict | None = None
    try:
        async with maker() as db:
            raw = await db.scalar(
                select(RawScan).where(RawScan.id == raw_id)
                .with_for_update(skip_locked=True))
            if raw is None:
                return "gone"
            if raw.client_scan_id is not None and (repeats := await db.scalar(
                    select(ProcessedScan.id).where(
                        ProcessedScan.client_scan_id == raw.client_scan_id))):
                client_scan_id = raw.client_scan_id
                await db.delete(raw)
                await db.commit()
                logger.info("raw scan %s dropped: its client scan id %s is already on "
                            "processed scan %s", raw_id, client_scan_id, repeats)
                return "duplicate"
            steps: list = []
            attempted_at = datetime.now(UTC)
            match = await match_scan(db, raw.scanned_value,
                                    scan_type=raw.scan_type, trace=steps)
            trace = trace_record(raw.scanned_value, raw.scan_type, steps,
                                 match, attempted_at)
            if match is None:
                raw.match_attempted_at = attempted_at
                raw.match_trace = trace
                await db.commit()
                return "unmatched"
            processed = ProcessedScan(
                **{f: getattr(raw, f) for f in _COPY_FIELDS},
                match_trace=trace,
                raw_scan_id=raw.id, match_type=match.match_type,
                asset_id=(match.target_id
                          if match.match_type == "asset" else None),
                container_id=(match.target_id
                              if match.match_type == "container" else None),
                person_id=(match.target_id
                           if match.match_type == "person" else None),
                processed_at=datetime.now(UTC))
            db.add(processed)
            await db.flush()
            if match.match_type == "asset":
                asset = await db.get(Asset, match.target_id)
                if (asset.last_seen_at is None
                        or asset.last_seen_at < raw.scanned_at):
                    asset.last_seen_at = raw.scanned_at
            # An off-move scan is only a sighting: the engine runs just the
            # rules that ask for one, in the station's move
            # (raw.initiative_id; any other scan ignores it).
            await apply_rules(db, processed,
                              off_move_initiative_id=raw.initiative_id,
                              matched_on=match.matched_on,
                              received_at=raw.created_at)
            await db.delete(raw)
            await db.commit()
            return "matched"
    except RuleExecutionError as err:
        logger.exception("raw scan %s: rule failed", raw_id)
        await _stamp_error(maker, raw_id, err, trace)
        return "error"
    except Exception as err:
        logger.exception("raw scan %s: processing failed", raw_id)
        await _stamp_error(maker, raw_id, err, trace)
        return "error"


def lane_count() -> int:
    """Scans the worker runs at once: the setting, kept between 1 and the
    database pool size (each lane holds one connection)."""
    settings = get_settings()
    return max(1, min(settings.scan_worker_lanes, settings.database_pool_size))


async def _plan_match(maker, raw_id: int) -> Match | None:
    """What the scan would match right now, in its own short session; None
    for a missing row. Raises when planning fails (plan_groups decides)."""
    async with maker() as db:
        row = (await db.execute(
            select(RawScan.scanned_value, RawScan.scan_type)
            .where(RawScan.id == raw_id))).first()
        if row is None:
            return None
        return await match_scan(db, row.scanned_value, scan_type=row.scan_type)


async def _containers_of(maker, asset_ids: set) -> dict:
    """asset id -> the ids of the containers it is in."""
    containers: dict = {}
    async with maker() as db:
        rows = await db.execute(
            select(ContainerAsset.asset_id, ContainerAsset.container_id)
            .where(ContainerAsset.asset_id.in_(asset_ids)))
        for asset_id, container_id in rows:
            containers.setdefault(asset_id, set()).add(container_id)
    return containers


async def plan_groups(maker, ids: list[int], lanes: int) -> list[list[int]]:
    """Split `ids` into groups that may run side by side: scans that touch
    the same asset, container or person (an asset touches its container
    too) share a group, transitively. Each group is in ascending id order;
    groups come back ordered by their lowest id.

    A scan whose planning fails (a dropped connection, say) is planned once
    more, alone, after the others. Only a second failure makes it touch
    nothing: process_raw_scan records the failure when it runs the scan."""
    ids = list(dict.fromkeys(ids))
    gate = asyncio.Semaphore(max(1, lanes))
    failed: list[int] = []

    async def plan(raw_id: int) -> Match | None:
        async with gate:
            try:
                return await _plan_match(maker, raw_id)
            except Exception:
                logger.debug("raw scan %s: planning failed; planned again alone",
                             raw_id, exc_info=True)
                failed.append(raw_id)
                return None

    async with asyncio.TaskGroup() as tg:
        planned = [tg.create_task(plan(raw_id)) for raw_id in ids]
    by_id = {raw_id: t.result() for raw_id, t in zip(ids, planned, strict=True)}
    for raw_id in sorted(failed):
        try:
            by_id[raw_id] = await _plan_match(maker, raw_id)
        except Exception:
            logger.debug("raw scan %s: planning failed again; it touches nothing",
                         raw_id, exc_info=True)
    matches = [by_id[raw_id] for raw_id in ids]

    asset_ids = {m.target_id for m in matches
                 if m is not None and m.match_type == "asset"}
    try:
        containers = await _containers_of(maker, asset_ids) if asset_ids else {}
    except Exception:
        # Without containers nothing safe can be split off: run the whole
        # batch as one group, in id order.
        logger.warning("container lookup failed; running %d scans in one lane",
                       len(ids), exc_info=True)
        return [sorted(ids)]

    parent = {raw_id: raw_id for raw_id in ids}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    owner: dict[tuple, int] = {}   # thing touched -> first scan touching it
    for raw_id, match in zip(ids, matches, strict=True):
        if match is None:
            continue
        touched = [(match.match_type, match.target_id)]
        if match.match_type == "asset":
            touched += [("container", cid)
                        for cid in containers.get(match.target_id, ())]
        for thing in touched:
            if thing in owner:
                parent[find(raw_id)] = find(owner[thing])
            else:
                owner[thing] = raw_id

    groups: dict[int, list[int]] = {}
    for raw_id in sorted(ids):
        groups.setdefault(find(raw_id), []).append(raw_id)
    return sorted(groups.values(), key=lambda g: g[0])


async def _run_groups(maker, groups: list[list[int]], lanes: int) -> None:
    """Groups side by side, at most `lanes` at once; one group's scans one
    at a time in order. On cancellation every lane is cancelled and
    awaited before this returns."""
    gate = asyncio.Semaphore(max(1, lanes))

    async def lane(group: list[int]) -> None:
        async with gate:
            for raw_id in group:
                try:
                    # looked up at call time so tests can wrap it
                    await process_raw_scan(maker, raw_id)
                except Exception:
                    logger.exception("raw scan %s: lane failed", raw_id)

    async with asyncio.TaskGroup() as tg:
        for group in groups:
            tg.create_task(lane(group))


async def run_once(maker) -> bool:
    """One batch pass. The slow sweep re-tries previously attempted rows
    (late-registered tags); it runs at most every RETRY_SWEEP_SECONDS."""
    global _last_sweep, _handled
    async with maker() as db:
        ids = list((await db.scalars(
            select(RawScan.id)
            .where(RawScan.match_attempted_at.is_(None))
            .order_by(RawScan.id).limit(FRESH_LIMIT))).all())
        wall_now = datetime.now(UTC)
        if (_last_sweep is None
                or (wall_now - _last_sweep).total_seconds()
                >= RETRY_SWEEP_SECONDS):
            cutoff = (_last_sweep if _last_sweep is not None
                      else wall_now - timedelta(seconds=RETRY_SWEEP_SECONDS))
            ids += (await db.scalars(
                select(RawScan.id)
                .where(RawScan.match_attempted_at < cutoff)
                .order_by(RawScan.match_attempted_at).limit(BATCH_LIMIT))).all()
            _last_sweep = wall_now
    ids = list(dict.fromkeys(ids))
    if not ids:
        return False
    lanes = lane_count()
    await _run_groups(maker, await plan_groups(maker, ids, lanes), lanes)
    _handled += len(ids)
    return True


_STATE_WORDS = {
    "held": "is active: it holds the lock",
    "taken": "on standby: another scan worker holds the lock",
    "unreachable": "on standby: its lock connection cannot be opened, so it "
                   "processes no scans",
}


async def run_forever(poll_seconds: float = 2.0) -> None:
    from serversherpa.db.engine import get_sessionmaker
    from serversherpa.system.admin_config import poll_workers_paused
    from serversherpa.system.db_logging import install
    from serversherpa.system.registry import start_heartbeat

    global _handled
    install("scan-matching-worker")
    pause_state = {"paused": False}
    check_state = {}
    heartbeat = start_heartbeat("scan-matching-worker", "worker",
                                meta_fn=lambda: dict(pause_state))
    # Cuts the idle wait short when a scan is saved; the poll below stays
    # the safety net when the listen connection is down.
    wake = WakeListener()
    # Only the lock holder claims scans (scans/active.py): two slots run a
    # worker each against one database.
    lock = active.ActiveLock()
    try:
        await wake.ensure()
        await lock.acquire()
        state = lock.reason
        logger.info("scan-matching worker online — %d lanes, batch %d, sweep "
                    "every %ds, wake-up connection %s, %s", lane_count(), FRESH_LIMIT,
                    RETRY_SWEEP_SECONDS, "up" if wake.connected else "down (polling)",
                    _STATE_WORDS[state])
        maker = get_sessionmaker()
        loop = asyncio.get_running_loop()
        _handled = 0
        # The rate window opens with the first pass that handles a scan after
        # the last rate line, so idle time before a burst is not counted.
        window_start: float | None = None
        was_holding = False
        while True:
            # read-only mode's "also pause background services": idle (still
            # heart-beating as paused) until the flag clears — no work lost.
            # The lock is kept.
            if await poll_workers_paused(maker, check_state):
                if not pause_state["paused"]:
                    logger.info("paused by read-only maintenance mode")
                pause_state["paused"] = True
                await asyncio.sleep(poll_seconds)
                continue
            if pause_state["paused"]:
                logger.info("resumed")
            pause_state["paused"] = False
            holding = lock.held and await lock.check()
            if not holding:
                holding = await lock.acquire()
            reason = "held" if holding else lock.reason
            if reason != state:
                logger.info("scan-matching worker %s", _STATE_WORDS[reason])
                state = reason
            if not holding:
                was_holding = False
                # Standby: claim nothing, ignore wake-up signals, try again
                # next poll.
                await asyncio.sleep(poll_seconds)
                continue
            if not was_holding:
                # Newly the lock holder: a job still running was left by a
                # worker that is gone, so fail it. Only the holder may do
                # this; a standby worker would fail the active one's job.
                try:
                    await reprocess.fail_stale_jobs(maker)
                except Exception:
                    logger.exception("could not fail stale reprocess jobs")
            was_holding = True
            # A queued reprocess job runs before the next scan pass.
            try:
                job_id = await reprocess.claim_next_job(maker)
            except Exception:
                logger.exception("could not claim a reprocess job")
                job_id = None
            if job_id is not None:
                try:
                    await reprocess.run_job(maker, job_id)
                except Exception as exc:
                    # run_job records a failed replay itself; this is its
                    # own bookkeeping failing (a dropped connection).
                    logger.exception("reprocess job %s could not run", job_id)
                    await _fail_job_left_running(maker, job_id, exc)
                continue
            # Cleared before the pass: a scan saved during it still ends
            # the wait after it.
            wake.clear()
            pass_start = loop.time()
            worked = await run_once(maker)
            if window_start is None and _handled > 0:
                window_start = pass_start
            if window_start is not None:
                elapsed = loop.time() - window_start
                if elapsed >= RATE_LOG_SECONDS:
                    logger.info("handled %d scans in %.0fs (%.1f per second), "
                                "%d lanes", _handled, elapsed,
                                _handled / max(elapsed, 0.001), lane_count())
                    _handled = 0
                    window_start = None
            if not worked:
                await wake.ensure()
                await wake.wait(poll_seconds)
    finally:
        # Each step runs even if the one before raises or is cancelled
        # again; the lock connection goes before the heartbeat is awaited.
        try:
            await lock.release()
        finally:
            try:
                await wake.close()
            finally:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)
