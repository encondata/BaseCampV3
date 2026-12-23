"""Reprocess scans: replay one move's last 24 hours of device scans, oldest
first, through the current status rules. A dry run reports and keeps
nothing; an Apply keeps everything or, on a failure, nothing."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from serversherpa.db.engine import get_sessionmaker
from serversherpa.db.models import (
    Asset, AuditLog, Container, ContainerAsset, Initiative, InitiativeAsset,
    ProcessedScan, ScanReprocessJob, Site, StatusRule, StatusRuleAction,
    StatusRuleExecution,
)
from serversherpa.scans import record_json, reprocess
from serversherpa.status_rules.catalog import ACTIONS, ActionDef
from serversherpa.status_rules.engine import RuleExecutionError, invalidate_cache

A, B, C = "rfid_1_cage_exit", "rfid_2_loading_dock", "rfid_3_staging"


@pytest.fixture(autouse=True)
def _fresh():
    invalidate_cache()
    yield
    invalidate_cache()


def _rule(status, *, match="asset", actions=None):
    r = StatusRule(name=f"Set {status}", trigger_status=status,
                   trigger_match_type=match, priority=10, enabled=True)
    actions = actions or [("set_initiative_asset_status", {"status": status}),
                          ("set_asset_status", {"status": status})]
    for i, (atype, params) in enumerate(actions, 1):
        r.actions.append(StatusRuleAction(position=i, action_type=atype,
                                          params=params))
    return r


def _scan(asset, move, status, minutes_ago, *, raw_id=1, off_move=False,
          container=None):
    at = datetime.now(UTC) - timedelta(minutes=minutes_ago)
    return ProcessedScan(
        scanned_value=(container.name if container else asset.serial_number),
        scan_type="rfid", status=status, scanned_at=at, processed_at=at,
        device_id="dock-1", raw_scan_id=raw_id, off_move=off_move,
        match_type="container" if container else "asset",
        asset_id=None if container else asset.id,
        container_id=container.id if container else None,
        initiative_id=move.id if move else None,
        match_trace={"matched_on": "rfid_tag"})


async def _scene(db, *, n_assets=2, on_move=True):
    """Move M (was Planned, now In progress) with assets at
    loaded_in_system, and the three rules A, B, C."""
    site = Site(name="DAL-7")
    move = Initiative(name="Move M", initiative_type="move",
                      status="in_progress")
    db.add_all([site, move, _rule(A), _rule(B), _rule(C)])
    await db.flush()
    assets = []
    for i in range(1, n_assets + 1):
        a = Asset(name=f"test-server-0{i}", serial_number=f"SN-{i}",
                  status="unknown", site_id=site.id)
        db.add(a)
        await db.flush()
        if on_move:
            db.add(InitiativeAsset(initiative_id=move.id, asset_id=a.id,
                                   status="loaded_in_system"))
        assets.append(a)
    await db.flush()
    return move, assets


async def _job(db, move, mode):
    job = ScanReprocessJob(initiative_id=move.id, mode=mode, status="running",
                           started_at=datetime.now(UTC))
    db.add(job)
    await db.commit()
    return job.id


async def _run(db, move, mode):
    job_id = await _job(db, move, mode)
    await reprocess.run_job(get_sessionmaker(), job_id)
    async with get_sessionmaker()() as check:
        return await check.get(ScanReprocessJob, job_id)


async def _abc(db, move, assets):
    """Each asset scanned A, then B, then C, ten minutes apart. Inserted out
    of order (C, A, B, last asset first), so only the replay's own ordering
    puts them right."""
    now = datetime.now(UTC)
    raw = 1
    for i, a in reversed(list(enumerate(assets))):
        for status, ago in ((C, 10), (A, 30), (B, 20)):
            scan = _scan(a, move, status, ago, raw_id=raw)
            # asset i's scans a second after asset i-1's
            scan.scanned_at = scan.processed_at = (
                now - timedelta(minutes=ago, seconds=-i))
            db.add(scan)
            await db.flush()
            raw += 1


async def _move_rows(move):
    async with get_sessionmaker()() as check:
        rows = await check.execute(
            select(Asset.name, InitiativeAsset.status, Asset.status)
            .join(InitiativeAsset, InitiativeAsset.asset_id == Asset.id)
            .where(InitiativeAsset.initiative_id == move.id)
            .order_by(Asset.name))
        return [tuple(r) for r in rows]


async def _executions():
    async with get_sessionmaker()() as check:
        return (await check.scalars(
            select(StatusRuleExecution).order_by(StatusRuleExecution.id))).all()


async def test_dry_run_reports_and_changes_nothing(db):
    move, assets = await _scene(db)
    await _abc(db, move, assets)
    job = await _run(db, move, "dry_run")

    assert job.status == "done", job.error
    assert job.finished_at is not None
    assert job.scans_total == 6 and job.scans_done == 6
    r = job.results
    assert r["scans"] == 6
    assert r["assets_touched"] == 2
    assert r["assets_changed"] == 2
    assert r["assets_unchanged"] == 0
    assert r["hand_edits_overwritten"] == 0
    assert r["containers_changed"] == 0
    assert r["executions"] == 6
    assert r["skipped"] == {}
    assert [c["name"] for c in r["changed"]] == ["test-server-01",
                                                 "test-server-02"]
    first = r["changed"][0]
    assert first == {
        "asset_id": str(assets[0].id), "name": "test-server-01",
        "serial_number": "SN-1",
        "move_status": ["loaded_in_system", C],
        "asset_status": ["unknown", C],
        "site": ["DAL-7", "DAL-7"], "location_detail": ["", ""],
        "source_verified": [None, None],
        "destination_verified": [None, None],
        "hand_edit_overwritten": False}
    assert await _move_rows(move) == [
        ("test-server-01", "loaded_in_system", "unknown"),
        ("test-server-02", "loaded_in_system", "unknown")]
    assert await _executions() == []
    async with get_sessionmaker()() as check:
        assert (await check.scalars(select(AuditLog).where(
            AuditLog.action == "scans_reprocess"))).all() == []


def _spy_order(monkeypatch) -> list:
    """Record (asset id, status) for each scan the replay runs, in order."""
    order = []
    real = reprocess.apply_rules

    async def spy(db, scan, **kw):
        order.append((scan.asset_id, scan.status))
        return await real(db, scan, **kw)

    monkeypatch.setattr(reprocess, "apply_rules", spy)
    return order


async def test_apply_replays_oldest_first_and_tags_executions(db, monkeypatch):
    move, assets = await _scene(db)
    await _abc(db, move, assets)
    order = _spy_order(monkeypatch)
    job = await _run(db, move, "apply")

    assert job.status == "done", job.error
    # oldest first across the move, though inserted C, A, B, last asset first
    a1, a2 = assets[0].id, assets[1].id
    assert order == [(a1, A), (a2, A), (a1, B), (a2, B), (a1, C), (a2, C)]
    assert job.results["scans"] == 6
    assert job.results["executions"] == 6
    assert await _move_rows(move) == [
        ("test-server-01", C, C), ("test-server-02", C, C)]
    executions = await _executions()
    assert len(executions) == 6
    assert {e.reprocess_job_id for e in executions} == {job.id}
    async with get_sessionmaker()() as check:
        log = (await check.scalars(select(AuditLog).where(
            AuditLog.action == "scans_reprocess"))).one()
        assert log.entity_type == "initiative"
        assert log.entity_id == str(move.id)
        assert log.changes == {"job_id": str(job.id), "scans": 6,
                               "assets_changed": 2}
        # the Scan Raw view says which executions are replays
        ps = (await check.scalars(select(ProcessedScan).where(
            ProcessedScan.status == C).limit(1))).one()
        record = await record_json.processed_scan_record(check, ps)
        assert [r["reprocess_job_id"] for r in record["rules"]] == [job.id]


async def test_reprocess_still_replays_every_scan(db):
    """The older-scan check is off in a replay: a status dated later (here a
    hand edit) refuses none of the scans, and the last one replayed leaves
    its own time."""
    move, assets = await _scene(db, n_assets=1)
    await _abc(db, move, assets)
    row = (await db.scalars(select(InitiativeAsset))).one()
    now = datetime.now(UTC)
    for thing in (row, assets[0]):
        thing.status, thing.status_at = "racked", now
    await db.flush()
    job = await _run(db, move, "apply")

    assert job.status == "done", job.error
    assert job.results["skipped"] == {}
    assert await _move_rows(move) == [("test-server-01", C, C)]
    async with get_sessionmaker()() as check:
        last = await check.scalar(select(ProcessedScan.scanned_at).where(
            ProcessedScan.status == C))
        assert (await check.get(InitiativeAsset, row.id)).status_at == last
        assert (await check.get(Asset, assets[0].id)).status_at == last


async def test_same_scan_time_replays_in_processed_order(db, monkeypatch):
    """Two scans with one scanned_at replay in the order they were
    processed, whatever their ids or the order they were saved in."""
    move, assets = await _scene(db, n_assets=1)
    asset = assets[0]
    first, second = _scan(asset, move, A, 10, raw_id=1), \
        _scan(asset, move, B, 10, raw_id=2)
    second.scanned_at = first.scanned_at
    second.processed_at = first.processed_at + timedelta(seconds=1)
    # ids in the opposite order, so an id tie-break alone would get it wrong
    first.id = uuid.UUID(int=2)
    second.id = uuid.UUID(int=1)
    db.add(second)
    await db.flush()
    db.add(first)
    await db.flush()
    order = _spy_order(monkeypatch)
    job = await _run(db, move, "apply")

    assert job.status == "done", job.error
    assert order == [(asset.id, A), (asset.id, B)]
    assert await _move_rows(move) == [("test-server-01", B, B)]


async def test_apply_keeps_nothing_when_the_job_was_failed_meanwhile(
        db, monkeypatch):
    """A worker that took the lock after this one lost it fails the job as
    stale. The replay that finishes later keeps nothing and leaves the job
    failed."""
    move, assets = await _scene(db)
    await _abc(db, move, assets)
    real = reprocess._replay

    async def replay_then_lose_the_lock(db, maker, job_id, *args):
        results = await real(db, maker, job_id, *args)
        assert await reprocess.fail_stale_jobs(maker) == 1
        return results

    monkeypatch.setattr(reprocess, "_replay", replay_then_lose_the_lock)
    job = await _run(db, move, "apply")

    assert job.status == "failed"
    assert job.error == reprocess.STALE_ERROR
    assert job.results is None
    assert await _move_rows(move) == [
        ("test-server-01", "loaded_in_system", "unknown"),
        ("test-server-02", "loaded_in_system", "unknown")]
    assert await _executions() == []
    async with get_sessionmaker()() as check:
        assert (await check.scalars(select(AuditLog).where(
            AuditLog.action == "scans_reprocess"))).all() == []


def test_error_text_names_a_cause_with_no_message():
    exc = RuleExecutionError(None, "Set C", ValueError())
    exc.__cause__ = ValueError()
    at = datetime(2026, 12, 16, 14, 5, tzinfo=UTC)
    text = reprocess._error_text(exc, {"value": "SN-1", "scanned_at": at})
    assert text == "Rule 'Set C' failed on SN-1 at 2026-12-16 14:05 UTC: ValueError"
    assert reprocess._error_text(RuntimeError(), {}) == "RuntimeError"


async def test_progress_is_written_as_it_goes(db, monkeypatch):
    move, assets = await _scene(db)
    await _abc(db, move, assets)
    monkeypatch.setattr(reprocess, "PROGRESS_EVERY", 2)
    writes = []
    real = reprocess._set_progress

    async def spy(maker, job_id, **fields):
        writes.append(fields)
        await real(maker, job_id, **fields)

    monkeypatch.setattr(reprocess, "_set_progress", spy)
    job = await _run(db, move, "dry_run")

    assert job.status == "done", job.error
    assert writes == [{"scans_total": 6, "scans_done": 0},
                      {"scans_done": 2}, {"scans_done": 4},
                      {"scans_done": 6}]


async def test_only_last_24_hours(db):
    move, assets = await _scene(db, n_assets=1)
    db.add_all([_scan(assets[0], move, C, 25 * 60, raw_id=1),
                _scan(assets[0], move, A, 120, raw_id=2)])
    await db.flush()
    job = await _run(db, move, "apply")

    assert job.status == "done", job.error
    assert job.results["scans"] == 1
    assert await _move_rows(move) == [("test-server-01", A, A)]


async def test_hand_edits_and_off_move_are_not_replayed(db):
    move, assets = await _scene(db, n_assets=1)
    asset = assets[0]
    db.add(_scan(asset, move, A, 60, raw_id=1))
    db.add(_scan(asset, move, B, 30, raw_id=None))      # a hand edit
    db.add(_scan(asset, move, C, 10, raw_id=3, off_move=True))
    # The hand edit's result on the move row.
    row = (await db.scalars(select(InitiativeAsset))).one()
    row.status = B
    asset.status = B
    await db.flush()
    job = await _run(db, move, "dry_run")

    assert job.status == "done", job.error
    assert job.results["scans"] == 1
    assert job.results["hand_edits_overwritten"] == 1
    entry = job.results["changed"][0]
    assert entry["move_status"] == [B, A]
    assert entry["hand_edit_overwritten"] is True


async def test_scans_of_other_moves_are_ignored(db):
    move, assets = await _scene(db, n_assets=1)
    other = Initiative(name="Move N", initiative_type="move",
                       status="in_progress")
    db.add(other)
    await db.flush()
    db.add(InitiativeAsset(initiative_id=other.id, asset_id=assets[0].id,
                           status="loaded_in_system"))
    db.add(_scan(assets[0], other, C, 10, raw_id=1))
    await db.flush()
    job = await _run(db, move, "apply")

    assert job.status == "done", job.error
    assert job.results["scans"] == 0
    async with get_sessionmaker()() as check:
        n_row = (await check.scalars(select(InitiativeAsset).where(
            InitiativeAsset.initiative_id == other.id))).one()
        assert n_row.status == "loaded_in_system"


async def test_asset_left_the_move_skips_and_job_succeeds(db):
    move, assets = await _scene(db, n_assets=1, on_move=False)
    db.add(_scan(assets[0], move, A, 10, raw_id=1))
    await db.flush()
    job = await _run(db, move, "apply")

    assert job.status == "done", job.error
    assert job.results["scans"] == 1
    assert job.results["skipped"] == {"asset_not_on_scan_move": 1}
    entry = job.results["changed"][0]
    assert entry["move_status"] == [None, None]
    assert entry["asset_status"] == ["unknown", A]


async def test_nothing_to_replay(db):
    move, assets = await _scene(db, n_assets=1)
    db.add(_scan(assets[0], move, A, 10, raw_id=None))   # a hand edit only
    await db.flush()
    job = await _run(db, move, "dry_run")

    assert job.status == "done", job.error
    assert job.results == {
        "scans": 0, "assets_touched": 0, "assets_changed": 0,
        "assets_unchanged": 0, "hand_edits_overwritten": 0,
        "containers_changed": 0, "executions": 0, "skipped": {},
        "changed": []}


async def test_container_scans_counted(db):
    move, assets = await _scene(db, n_assets=1)
    crate = Container(name="crate-17", status="available")
    db.add(crate)
    db.add(_rule("rfid_10_dock_to_truck", match="container",
                 actions=[("set_container_status", {"status": "packed"})]))
    await db.flush()
    db.add(ContainerAsset(container_id=crate.id, asset_id=assets[0].id))
    db.add(_scan(None, move, "rfid_10_dock_to_truck", 5, raw_id=9,
                 container=crate))
    await db.flush()
    job = await _run(db, move, "apply")

    assert job.status == "done", job.error
    assert job.results["scans"] == 1
    assert job.results["containers_changed"] == 1
    assert job.results["changed"] == []
    async with get_sessionmaker()() as check:
        assert (await check.get(Container, crate.id)).status == "packed"


async def test_rule_failure_changes_nothing_and_fails_job(db, monkeypatch):
    async def boom(db, ctx, params):
        raise ValueError("no such shelf")

    monkeypatch.setitem(ACTIONS, "boom", ActionDef("boom", "Boom", (), boom))
    move, assets = await _scene(db, n_assets=1)
    bad = (await db.scalars(select(StatusRule).where(
        StatusRule.trigger_status == C))).one()
    db.add(StatusRuleAction(rule_id=bad.id, position=3, action_type="boom",
                            params={}))
    await _abc(db, move, assets)
    failing_id = (await db.scalars(select(ProcessedScan.id).where(
        ProcessedScan.status == C))).one()
    job = await _run(db, move, "apply")

    assert job.status == "failed"
    assert job.finished_at is not None
    assert job.error.startswith(f"Rule 'Set {C}' failed on SN-1 at ")
    assert job.error.endswith(" UTC: no such shelf")
    assert await _move_rows(move) == [
        ("test-server-01", "loaded_in_system", "unknown")]
    executions = await _executions()
    assert len(executions) == 1
    ex = executions[0]
    assert ex.reprocess_job_id == job.id
    assert ex.processed_scan_id == failing_id
    assert ex.rule_name == f"Set {C}"
    assert ex.conditions_met is True
    assert ex.error == job.error


async def test_claim_next_job_takes_oldest_queued(db):
    move, _ = await _scene(db, n_assets=0)
    now = datetime.now(UTC)
    newer = ScanReprocessJob(initiative_id=move.id, mode="dry_run",
                             created_at=now)
    older = ScanReprocessJob(initiative_id=move.id, mode="apply",
                             created_at=now - timedelta(minutes=5))
    done = ScanReprocessJob(initiative_id=move.id, mode="apply",
                            status="done",
                            created_at=now - timedelta(minutes=10))
    db.add_all([newer, older, done])
    await db.commit()

    assert await reprocess.claim_next_job(get_sessionmaker()) == older.id
    async with get_sessionmaker()() as check:
        row = await check.get(ScanReprocessJob, older.id)
        assert row.status == "running"
        assert row.started_at is not None
    assert await reprocess.claim_next_job(get_sessionmaker()) == newer.id
    assert await reprocess.claim_next_job(get_sessionmaker()) is None


async def test_fail_stale_jobs(db):
    move, _ = await _scene(db, n_assets=0)
    running = ScanReprocessJob(initiative_id=move.id, mode="apply",
                               status="running", started_at=datetime.now(UTC))
    queued = ScanReprocessJob(initiative_id=move.id, mode="dry_run")
    db.add_all([running, queued])
    await db.commit()

    assert await reprocess.fail_stale_jobs(get_sessionmaker()) == 1
    async with get_sessionmaker()() as check:
        row = await check.get(ScanReprocessJob, running.id)
        assert row.status == "failed"
        assert row.error == "The scan worker stopped before it finished"
        assert row.finished_at is not None
        assert (await check.get(ScanReprocessJob, queued.id)).status == "queued"
