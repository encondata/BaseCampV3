"""Worker semantics: true move on match, attempt stamping on no-match,
built-in last_seen_at, error rollback + error execution row, batch
pickup, and the slow retry sweep. run_forever smoke modeled on
test_notification_worker.py."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from serversherpa.db.engine import get_sessionmaker
from serversherpa.db.models import (
    Asset, Initiative, ProcessedScan, RawScan, ScanReprocessJob, StatusRule,
    StatusRuleAction, StatusRuleExecution, SystemProcess,
)
from serversherpa.scans import active, worker
from serversherpa.status_rules.engine import invalidate_cache
from tests.test_truck_crates import _waiting


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    invalidate_cache()
    monkeypatch.setattr(worker, "_last_sweep", None)
    yield
    invalidate_cache()


def _raw(value, *, status="rfid_4_into_cage", attempted=None,
         scan_type="barcode"):
    return RawScan(scanned_value=value, scan_type=scan_type, status=status,
                   scanned_at=datetime.now(UTC),
                   match_attempted_at=attempted)


async def test_match_moves_row_and_sets_last_seen(db):
    a = Asset(serial_number="SN-1")
    scan = _raw("SN-1")
    db.add_all([a, scan])
    await db.commit()

    result = await worker.process_raw_scan(get_sessionmaker(), scan.id)
    assert result == "matched"

    async with get_sessionmaker()() as check:
        assert (await check.scalars(select(RawScan))).all() == []
        moved = (await check.scalars(select(ProcessedScan))).one()
        assert moved.match_type == "asset"
        assert moved.asset_id == a.id
        assert moved.raw_scan_id == scan.id
        assert moved.scanned_value == "SN-1"
        seen = await check.get(Asset, a.id)
        assert seen.last_seen_at == moved.scanned_at


async def test_resent_scan_is_dropped_and_runs_no_rules(db, caplog):
    a = Asset(serial_number="SN-R", status="unknown")
    rule = StatusRule(name="Rack it", trigger_status="rfid_4_into_cage",
                      trigger_match_type="asset")
    rule.actions.append(StatusRuleAction(
        position=1, action_type="set_asset_status",
        params={"status": "racked"}))
    client_id = uuid.uuid4()
    first = _raw("SN-R")
    first.client_scan_id = client_id
    db.add_all([a, rule, first])
    await db.commit()
    assert await worker.process_raw_scan(get_sessionmaker(), first.id) == "matched"

    await db.refresh(a)
    assert a.status == "racked"
    a.status = "complete"   # the server moved on
    resent = _raw("SN-R")   # the kiosk never heard back and sends it again
    resent.client_scan_id = client_id
    db.add(resent)
    await db.commit()

    resent_id = resent.id
    with caplog.at_level("INFO", logger="serversherpa.scans.worker"):
        assert await worker.process_raw_scan(get_sessionmaker(), resent_id) == "duplicate"
    kept = await db.scalar(select(ProcessedScan.id))
    assert [r.getMessage() for r in caplog.records if r.name == "serversherpa.scans.worker"] == [
        (f"raw scan {resent_id} dropped: its client scan id {client_id} "
         f"is already on processed scan {kept}")]
    async with get_sessionmaker()() as check:
        assert (await check.get(Asset, a.id)).status == "complete"
        assert len((await check.scalars(select(ProcessedScan))).all()) == 1
        assert len((await check.scalars(select(StatusRuleExecution))).all()) == 1
        assert (await check.scalars(select(RawScan))).all() == []


async def test_the_index_stops_a_scan_another_worker_is_just_processing(db):
    """The other worker's processed row isn't committed yet, so the check can't see it: the
    index (migration 0137) makes this one wait and then fail with nothing written. The sweep
    finds the scan again and drops it."""
    asset = Asset(serial_number="SN-X", status="complete")
    rule = StatusRule(name="Rack it", trigger_status="rfid_4_into_cage",
                      trigger_match_type="asset")
    rule.actions.append(StatusRuleAction(
        position=1, action_type="set_asset_status", params={"status": "racked"}))
    raw = _raw("SN-X")
    raw.client_scan_id = client_id = uuid.uuid4()
    db.add_all([asset, rule, raw])
    await db.commit()
    make = get_sessionmaker()
    async with make() as other, make() as watching:
        other.add(ProcessedScan(
            scanned_value="SN-X", scan_type="barcode", scanned_at=raw.scanned_at,
            processed_at=datetime.now(UTC), match_type="asset", asset_id=asset.id,
            client_scan_id=client_id, raw_scan_id=raw.id))
        await other.flush()
        scan = asyncio.create_task(worker.process_raw_scan(make, raw.id))
        await _waiting(watching, 1)
        await other.commit()
        assert await scan == "error"

    async with make() as check:
        seen = await check.get(Asset, asset.id)
        assert (seen.status, seen.last_seen_at) == ("complete", None)
        assert len((await check.scalars(select(ProcessedScan))).all()) == 1
        error = (await check.scalars(select(StatusRuleExecution))).one()
        assert "uq_processed_scans_client_scan_id" in error.error
        assert (await check.get(RawScan, raw.id)).match_attempted_at is not None

    assert await worker.process_raw_scan(make, raw.id) == "duplicate"
    async with make() as check:
        assert (await check.scalars(select(RawScan))).all() == []
        assert len((await check.scalars(select(StatusRuleExecution))).all()) == 1


async def test_a_scan_is_dated_no_later_than_it_was_received(db):
    """The worker hands the rules the time the scan was received, not the
    time it got round to processing it."""
    a = Asset(serial_number="SN-FAST", status="unknown")
    rule = StatusRule(name="Rack it", trigger_status="rfid_4_into_cage",
                      trigger_match_type="asset")
    rule.actions.append(StatusRuleAction(
        position=1, action_type="set_asset_status", params={"status": "racked"}))
    received = datetime.now(UTC) - timedelta(hours=3)
    scan = _raw("SN-FAST")
    scan.scanned_at = datetime.now(UTC) + timedelta(days=1)   # a fast clock
    scan.created_at = received
    db.add_all([a, rule, scan])
    await db.commit()

    assert await worker.process_raw_scan(get_sessionmaker(), scan.id) == "matched"
    async with get_sessionmaker()() as check:
        asset = await check.get(Asset, a.id)
        assert (asset.status, asset.status_at) == ("racked", received)


async def test_scans_without_a_client_id_are_never_duplicates(db):
    db.add(Asset(serial_number="SN-NOID"))
    await db.commit()
    for _ in range(2):
        scan = _raw("SN-NOID")
        db.add(scan)
        await db.commit()
        assert await worker.process_raw_scan(get_sessionmaker(), scan.id) == "matched"
    async with get_sessionmaker()() as check:
        assert len((await check.scalars(select(ProcessedScan))).all()) == 2


async def test_no_match_stamps_and_row_stays(db):
    scan = _raw("nobody-home")
    db.add(scan)
    await db.commit()
    assert await worker.process_raw_scan(get_sessionmaker(), scan.id) == "unmatched"
    async with get_sessionmaker()() as check:
        row = (await check.scalars(select(RawScan))).one()
        assert row.match_attempted_at is not None


async def test_rule_error_rolls_back_and_logs_error_execution(db):
    a = Asset(serial_number="SN-2", status="unknown")
    rule = StatusRule(name="Boom", trigger_status="rfid_4_into_cage",
                      trigger_match_type="asset")
    rule.actions.append(StatusRuleAction(
        position=1, action_type="set_asset_status",
        params={"status": "not-a-key"}))
    scan = _raw("SN-2")
    db.add_all([a, rule, scan])
    await db.commit()

    assert await worker.process_raw_scan(get_sessionmaker(), scan.id) == "error"

    async with get_sessionmaker()() as check:
        raw = (await check.scalars(select(RawScan))).one()   # still raw
        assert raw.match_attempted_at is not None
        assert (await check.scalars(select(ProcessedScan))).all() == []
        asset = await check.get(Asset, a.id)
        assert asset.status == "unknown"                     # rolled back
        ex = (await check.scalars(select(StatusRuleExecution))).one()
        assert ex.error is not None
        assert ex.rule_name == "Boom"
        assert ex.processed_scan_id is None


async def test_run_once_picks_fresh_rows_and_sweeps_stale(db, monkeypatch):
    monkeypatch.setattr(worker, "RETRY_SWEEP_SECONDS", 0)
    a = Asset(serial_number="LATE-REG")
    fresh = _raw("nobody")
    stale = _raw("LATE-REG",
                 attempted=datetime.now(UTC) - timedelta(hours=1))
    db.add_all([a, fresh, stale])
    await db.commit()

    worked = await worker.run_once(get_sessionmaker())
    assert worked is True

    async with get_sessionmaker()() as check:
        # stale row matched now that the asset exists; fresh row stamped.
        assert (await check.scalars(select(ProcessedScan))).one().asset_id == a.id
        leftover = (await check.scalars(select(RawScan))).one()
        assert leftover.scanned_value == "nobody"
        assert leftover.match_attempted_at is not None

    assert await worker.run_once(get_sessionmaker()) is False   # all stamped


async def test_sweep_retries_oldest_attempted_first(db, monkeypatch):
    monkeypatch.setattr(worker, "RETRY_SWEEP_SECONDS", 0)
    monkeypatch.setattr(worker, "BATCH_LIMIT", 1)
    now = datetime.now(UTC)
    a = _raw("SWEEP-A", attempted=now - timedelta(hours=1))
    b = _raw("SWEEP-B", attempted=now - timedelta(hours=2))
    db.add_all([a, b])
    await db.commit()
    a_id, b_id, a_stamp = a.id, b.id, a.match_attempted_at

    await worker.run_once(get_sessionmaker())

    async with get_sessionmaker()() as check:
        a_after = await check.get(RawScan, a_id)
        b_after = await check.get(RawScan, b_id)
        # b has the older (more stale) match_attempted_at, so it must be
        # the row re-attempted this pass — its stamp is now newer than
        # a's original stamp. Under order_by(RawScan.id) this fails
        # because the lower-id row (a) is swept instead.
        assert b_after.match_attempted_at > a_stamp
        assert a_after.match_attempted_at == a_stamp


async def test_run_forever_heartbeats_and_stops(db):
    task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
    try:
        for _ in range(80):
            await asyncio.sleep(0.05)
            row = await db.scalar(select(SystemProcess).where(
                SystemProcess.name == "scan-matching-worker"))
            if row is not None:
                break
        assert row is not None
        assert row.kind == "worker"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_worker_off_move_scan_is_a_sighting(db):
    a = Asset(serial_number="SN-OFF", status="unknown")
    b = Asset(serial_number="SN-ON", status="unknown")
    rule = StatusRule(name="Caged", trigger_status="rfid_4_into_cage",
                      trigger_match_type="asset")
    rule.actions.append(StatusRuleAction(
        position=1, action_type="set_asset_status", params={"status": "in_container"}))
    off = _raw("SN-OFF")
    off.off_move = True
    on = _raw("SN-ON")
    db.add_all([a, b, rule, off, on])
    await db.commit()

    assert await worker.process_raw_scan(get_sessionmaker(), off.id) == "matched"
    assert await worker.process_raw_scan(get_sessionmaker(), on.id) == "matched"

    async with get_sessionmaker()() as check:
        p_off = (await check.scalars(select(ProcessedScan).where(
            ProcessedScan.scanned_value == "SN-OFF"))).one()
        assert p_off.off_move is True and p_off.asset_id == a.id
        p_on = (await check.scalars(select(ProcessedScan).where(
            ProcessedScan.scanned_value == "SN-ON"))).one()
        assert p_on.off_move is False
        assert (await check.get(Asset, a.id)).status == "unknown"      # no status change
        assert (await check.get(Asset, a.id)).last_seen_at is not None  # still a sighting
        assert (await check.get(Asset, b.id)).status == "in_container"   # normal scan changes it
        runs = (await check.scalars(select(StatusRuleExecution))).all()
        assert [r.processed_scan_id for r in runs] == [p_on.id]        # no rule for the off-move scan
        assert (await check.scalars(select(RawScan))).all() == []


async def test_worker_rfid_read_matches_tag_not_legacy_id(db):
    by_legacy = Asset(legacy_id=100222)
    by_rfid = Asset(rfid_tag="000000000000000000100222")
    scan = _raw("000000000000000000100222", scan_type="rfid")
    db.add_all([by_legacy, by_rfid, scan])
    await db.commit()

    assert await worker.process_raw_scan(get_sessionmaker(), scan.id) == "matched"

    async with get_sessionmaker()() as check:
        processed = (await check.scalars(select(ProcessedScan))).one()
        assert processed.asset_id == by_rfid.id
        ex = (await check.scalars(select(StatusRuleExecution))).all()
        assert ex == []      # no rule for this status — nothing logged


async def test_worker_rfid_read_never_falls_back_to_serial(db):
    db.add(Asset(serial_number="SN-ONLY"))
    scan = _raw("SN-ONLY", scan_type="rfid")
    db.add(scan)
    await db.commit()

    assert await worker.process_raw_scan(get_sessionmaker(), scan.id) == "unmatched"


async def test_worker_logs_the_match_on_each_execution(db):
    a = Asset(serial_number="SN-LOG", rfid_tag="E280LOG")
    db.add_all([a, StatusRule(name="Into cage", trigger_status="rfid_4_into_cage",
                              trigger_match_type="asset")])
    scan = _raw("E280LOG", scan_type="rfid")
    db.add(scan)
    await db.commit()

    assert await worker.process_raw_scan(get_sessionmaker(), scan.id) == "matched"

    async with get_sessionmaker()() as check:
        ex = (await check.scalars(select(StatusRuleExecution))).one()
        match = ex.actions_applied[0]["match"]
        assert (match["match_type"], match["matched_on"], match["id"]) == (
            "asset", "rfid_tag", str(a.id))


# ── match trace + kiosk match (migration 0125) ─────────────────────────


async def test_no_match_saves_the_trace_on_the_raw_row(db):
    scan = _raw("000000000000000100222", scan_type="rfid")
    db.add(scan)
    await db.commit()
    assert await worker.process_raw_scan(get_sessionmaker(), scan.id) == "unmatched"
    async with get_sessionmaker()() as check:
        row = (await check.scalars(select(RawScan))).one()
        t = row.match_trace
        assert t["outcome"] == "no_match" and t["mode"] == "rfid_tags_only"
        assert t["value"] == "000000000000000100222"
        assert [(s["field"], s["table"], s["hits"]) for s in t["steps"]] == [
            ("rfid_tag", "assets", 0), ("rfid_tag", "containers", 0),
            ("rfid_tag", "people", 0)]
        assert "RFID tag" in t["reason"]
        assert t["attempted_at"] == row.match_attempted_at.isoformat()


async def test_match_carries_trace_and_the_raw_context_to_processed(db):
    import uuid as _uuid

    from serversherpa.db.models import Initiative
    a = Asset(serial_number="SN-9", rfid_tag="E28011")
    other = Asset(serial_number="SN-10")
    move = Initiative(name="Trace move", initiative_type="move")
    db.add_all([a, other, move])
    await db.flush()
    client_id = _uuid.uuid4()
    scan = _raw("E28011", scan_type="rfid")
    scan.kiosk_asset_id = other.id          # the kiosk thought it was another asset
    scan.client_scan_id = client_id
    scan.scan_status = "rfid_4_into_cage"
    scan.initiative_id = move.id
    db.add(scan)
    await db.commit()

    assert await worker.process_raw_scan(get_sessionmaker(), scan.id) == "matched"
    async with get_sessionmaker()() as check:
        ps = (await check.scalars(select(ProcessedScan))).one()
        assert ps.kiosk_asset_id == other.id
        assert ps.client_scan_id == client_id
        assert ps.scan_status == "rfid_4_into_cage"
        assert ps.initiative_id == move.id
        t = ps.match_trace
        assert t["outcome"] == "matched" and t["matched_on"] == "rfid_tag"
        assert t["matched_id"] == str(a.id)
        assert t["steps"] == [{"field": "rfid_tag", "table": "assets", "hits": 1}]


async def test_rule_error_keeps_the_trace_with_the_error(db):
    a = Asset(serial_number="SN-11", status="unknown")
    rule = StatusRule(name="Boom", trigger_status="rfid_4_into_cage",
                      trigger_match_type="asset")
    rule.actions.append(StatusRuleAction(
        position=1, action_type="set_asset_status",
        params={"status": "not-a-key"}))
    scan = _raw("SN-11")
    db.add_all([a, rule, scan])
    await db.commit()

    assert await worker.process_raw_scan(get_sessionmaker(), scan.id) == "error"
    async with get_sessionmaker()() as check:
        t = (await check.scalars(select(RawScan))).one().match_trace
        assert t["outcome"] == "error" and t["matched"] is True
        assert t["matched_on"] == "serial_number"      # how far the matcher got
        assert t["error"] and "status rule failed" in t["reason"]


async def _job_status(job_id):
    async with get_sessionmaker()() as check:
        return await check.get(ScanReprocessJob, job_id)


async def _until_job(job_id, wanted, tries=100):
    row = None
    for _ in range(tries):
        row = await _job_status(job_id)
        if row.status in wanted:
            break
        await asyncio.sleep(0.05)
    return row


async def _move_with_job(db, *, status, mode="dry_run"):
    move = Initiative(name="Move R", initiative_type="move",
                      status="in_progress")
    db.add(move)
    await db.flush()
    job = ScanReprocessJob(initiative_id=move.id, mode=mode, status=status,
                           started_at=(datetime.now(UTC)
                                       if status == "running" else None))
    db.add(job)
    await db.commit()
    return job.id


async def test_run_forever_runs_a_queued_reprocess_job(db):
    job_id = await _move_with_job(db, status="queued")
    task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
    try:
        row = await _until_job(job_id, ("done", "failed"))
        assert row.status == "done", row.error
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_run_forever_fails_jobs_left_running(db):
    job_id = await _move_with_job(db, status="running")
    task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
    try:
        row = await _until_job(job_id, ("failed", "done"))
        assert row.status == "failed"
        assert row.error == "The scan worker stopped before it finished"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_standby_worker_claims_no_job(db, monkeypatch):
    class Standby(active.ActiveLock):
        held = False
        reason = "taken"

        async def acquire(self):
            return False

        async def check(self):
            return False

    monkeypatch.setattr(active, "ActiveLock", Standby)
    queued = await _move_with_job(db, status="queued")
    running = await _move_with_job(db, status="running")
    task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
    try:
        await asyncio.sleep(0.5)
        assert (await _job_status(queued)).status == "queued"
        assert (await _job_status(running)).status == "running"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_failing_reprocess_job_does_not_stop_the_loop(db, monkeypatch):
    from serversherpa.scans import reprocess
    calls = []

    async def boom(maker, job_id):
        calls.append(job_id)
        raise RuntimeError("database went away")

    monkeypatch.setattr(reprocess, "run_job", boom)
    await _move_with_job(db, status="queued")
    db.add_all([Asset(serial_number="SN-AFTER"), _raw("SN-AFTER")])
    await db.commit()
    task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
    try:
        for _ in range(100):
            await asyncio.sleep(0.05)
            left = await db.scalar(select(RawScan.id))
            if calls and left is None:
                break
        assert len(calls) == 1
        assert left is None          # the loop went on and matched the scan
        assert not task.done()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_job_left_running_by_a_failing_run_job_is_marked_failed(
        db, monkeypatch):
    """run_job's own bookkeeping failing leaves the job running; the worker
    marks it failed so its move isn't blocked until a restart."""
    from serversherpa.scans import reprocess

    async def boom(maker, job_id):
        raise RuntimeError("database went away")

    monkeypatch.setattr(reprocess, "run_job", boom)
    job_id = await _move_with_job(db, status="queued")
    task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
    try:
        row = await _until_job(job_id, ("failed", "done"))
        assert row.status == "failed"
        assert row.error == ("The scan worker couldn't finish the job: "
                             "database went away")
        assert row.finished_at is not None
        assert not task.done()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_worker_runs_no_batch_mid_job(db, monkeypatch):
    """While a reprocess job runs, a raw scan already waiting stays
    unprocessed; the worker matches it once the job is done."""
    from serversherpa.scans import reprocess
    real = reprocess.run_job
    seen = []

    async def slow_job(maker, job_id):
        for _ in range(5):            # the job takes a while
            await asyncio.sleep(0.05)
            async with maker() as check:
                seen.append(await check.scalar(select(RawScan.id)))
        await real(maker, job_id)

    monkeypatch.setattr(reprocess, "run_job", slow_job)
    job_id = await _move_with_job(db, status="queued")
    db.add_all([Asset(serial_number="SN-WAIT"), _raw("SN-WAIT")])
    await db.commit()
    raw_id = await db.scalar(select(RawScan.id))
    task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
    try:
        row = await _until_job(job_id, ("done", "failed"))
        assert row.status == "done", row.error
        assert seen == [raw_id] * 5   # no batch ran while the job did
        left = raw_id
        for _ in range(100):
            left = await db.scalar(select(RawScan.id))
            if left is None:
                break
            await asyncio.sleep(0.05)
        assert left is None           # matched after the job
        assert await db.scalar(select(ProcessedScan.id).where(
            ProcessedScan.raw_scan_id == raw_id)) is not None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_paused_worker_claims_no_job(db, monkeypatch):
    from serversherpa.system import admin_config

    async def paused(maker, state):
        return True

    monkeypatch.setattr(admin_config, "poll_workers_paused", paused)
    queued = await _move_with_job(db, status="queued")
    task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
    try:
        await asyncio.sleep(0.5)
        assert (await _job_status(queued)).status == "queued"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
