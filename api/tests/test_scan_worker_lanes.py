"""Lanes in the scan-matching worker (scans/worker.py): one pass runs
several scans at once, but scans of the same asset, or of assets in the
same container, run one at a time in raw id order, so the result is the
same as running the batch one scan at a time."""

import asyncio
import itertools
import logging
import time
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from serversherpa.config import get_settings
from serversherpa.db.engine import dispose_engine, get_sessionmaker
from serversherpa.db.models import (
    Asset,
    Container,
    ContainerAsset,
    Person,
    ProcessedScan,
    RawScan,
    StatusRule,
    StatusRuleAction,
    StatusRuleExecution,
)
from serversherpa.scans import worker
from serversherpa.status_rules.catalog import ACTIONS
from serversherpa.status_rules.engine import invalidate_cache
from tests.test_scan_worker import _raw


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    invalidate_cache()
    monkeypatch.setattr(worker, "_last_sweep", None)
    yield
    invalidate_cache()
    get_settings.cache_clear()


def _lanes(monkeypatch, n: int) -> None:
    monkeypatch.setenv("SS_SCAN_WORKER_LANES", str(n))
    get_settings.cache_clear()


class Spy:
    """Wraps worker.process_raw_scan: records (start, end) per raw id and
    the peak number in flight. The short sleep before delegating makes
    overlapping calls observable."""

    def __init__(self, real):
        self.real = real
        self.calls: dict[int, tuple[float, float]] = {}
        self.order: list[int] = []
        self.in_flight = 0
        self.peak = 0

    async def __call__(self, maker, raw_id):
        loop = asyncio.get_running_loop()
        start = loop.time()
        self.order.append(raw_id)
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        try:
            await asyncio.sleep(0.05)
            return await self.real(maker, raw_id)
        finally:
            self.in_flight -= 1
            self.calls[raw_id] = (start, loop.time())

    def reset(self):
        self.calls.clear()
        self.order.clear()
        self.peak = 0


@pytest.fixture
def spy(monkeypatch):
    s = Spy(worker.process_raw_scan)
    monkeypatch.setattr(worker, "process_raw_scan", s)
    return s


def overlap(a: tuple[float, float], b: tuple[float, float]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def _status_rule(trigger: str, to: str, match: str = "asset") -> StatusRule:
    rule = StatusRule(name=f"{trigger} -> {to}", trigger_status=trigger,
                      trigger_match_type=match)
    rule.actions.append(StatusRuleAction(
        position=1, action_type="set_asset_status", params={"status": to}))
    return rule


async def _processed_raw_ids() -> set[int]:
    async with get_sessionmaker()() as s:
        return set((await s.scalars(select(ProcessedScan.raw_scan_id))).all())


async def test_same_asset_by_serial_and_tag_keeps_arrival_order(db, spy, monkeypatch):
    _lanes(monkeypatch, 8)
    db.add_all([_status_rule("rfid_1_cage_exit", "rfid_1_cage_exit"),
                _status_rule("rfid_4_into_cage", "rfid_4_into_cage")])
    await db.commit()
    for i in range(10):
        spy.reset()
        a = Asset(serial_number=f"SN-1-{i}", rfid_tag=f"E2801{i:02d}",
                  status="unknown")
        first = _raw(f"E2801{i:02d}", scan_type="rfid", status="rfid_1_cage_exit")
        db.add_all([a, first])
        await db.commit()
        second = _raw(f"SN-1-{i}", status="rfid_4_into_cage")
        db.add(second)
        others = [Asset(serial_number=f"OTHER-{i}-{n}") for n in range(30)]
        db.add_all(others)
        db.add_all([_raw(f"OTHER-{i}-{n}", status="rfid_2_loading_dock")
                    for n in range(30)])
        await db.commit()

        assert await worker.run_once(get_sessionmaker()) is True

        async with get_sessionmaker()() as check:
            assert (await check.get(Asset, a.id)).status == "rfid_4_into_cage"
        assert spy.calls[first.id][1] <= spy.calls[second.id][0]
        assert len(spy.calls) == 32


async def _contained(db, container: Container, *assets: Asset) -> None:
    db.add_all([container, *assets])
    await db.flush()
    db.add_all([ContainerAsset(container_id=container.id, asset_id=a.id)
                for a in assets])


async def test_assets_in_one_container_never_overlap(db, spy, monkeypatch):
    _lanes(monkeypatch, 8)
    a, b = Asset(serial_number="IN-C-A"), Asset(serial_number="IN-C-B")
    d, e = Asset(serial_number="LOOSE-D"), Asset(serial_number="IN-F-E")
    await _contained(db, Container(name="crate-C"), a, b)
    await _contained(db, Container(name="crate-F"), e)
    db.add(d)
    scans = {k: _raw(v) for k, v in (("A", "IN-C-A"), ("B", "IN-C-B"),
                                     ("D", "LOOSE-D"), ("E", "IN-F-E"))}
    db.add_all(scans.values())
    await db.commit()

    await worker.run_once(get_sessionmaker())

    t = {k: spy.calls[s.id] for k, s in scans.items()}
    assert not overlap(t["A"], t["B"])
    assert t["A"][1] <= t["B"][0]
    pairs = [("A", "D"), ("A", "E"), ("B", "D"), ("B", "E"), ("D", "E")]
    assert any(overlap(t[x], t[y]) for x, y in pairs)


async def test_container_scan_shares_a_lane_with_its_assets(db, spy, monkeypatch):
    _lanes(monkeypatch, 8)
    a = Asset(serial_number="CRATED-A")
    await _contained(db, Container(name="crate-7"), a)
    by_name = _raw("crate-7")
    db.add(by_name)
    await db.commit()
    of_asset = _raw("CRATED-A")
    db.add(of_asset)
    await db.commit()

    await worker.run_once(get_sessionmaker())

    assert spy.calls[by_name.id][1] <= spy.calls[of_asset.id][0]
    assert await _processed_raw_ids() == {by_name.id, of_asset.id}


async def test_two_scans_of_one_person_stay_in_order(db, spy, monkeypatch):
    _lanes(monkeypatch, 8)
    db.add(Person(first_name="Badge", last_name="Order", rfid_tag="E280PERSON"))
    first = _raw("E280PERSON", scan_type="rfid", status="rfid_2_loading_dock")
    db.add(first)
    await db.commit()
    second = _raw("E280PERSON", scan_type="rfid", status="rfid_2_loading_dock")
    db.add(second)
    db.add_all([Asset(serial_number=f"BESIDE-{n}") for n in range(6)])
    db.add_all([_raw(f"BESIDE-{n}") for n in range(6)])
    await db.commit()

    assert await worker.run_once(get_sessionmaker()) is True

    assert not overlap(spy.calls[first.id], spy.calls[second.id])
    assert spy.calls[first.id][1] <= spy.calls[second.id][0]
    async with get_sessionmaker()() as s:
        types = set((await s.scalars(
            select(ProcessedScan.match_type)
            .where(ProcessedScan.raw_scan_id.in_([first.id, second.id])))).all())
    assert types == {"person"}


async def test_different_assets_run_at_the_same_time(db, spy, monkeypatch):
    _lanes(monkeypatch, 8)
    db.add_all([Asset(serial_number=f"PAR-{n}") for n in range(16)])
    db.add_all([_raw(f"PAR-{n}") for n in range(16)])
    await db.commit()

    await worker.run_once(get_sessionmaker())

    assert 1 < spy.peak <= 8
    assert len(await _processed_raw_ids()) == 16


async def test_lanes_setting_is_capped(monkeypatch):
    _lanes(monkeypatch, 0)
    assert worker.lane_count() == 1
    _lanes(monkeypatch, 500)
    assert worker.lane_count() == get_settings().database_pool_size
    monkeypatch.delenv("SS_SCAN_WORKER_LANES", raising=False)
    get_settings.cache_clear()
    assert get_settings().scan_worker_lanes == 8
    assert worker.lane_count() == 8


async def test_one_lane_runs_one_at_a_time(db, spy, monkeypatch):
    _lanes(monkeypatch, 1)
    db.add_all([Asset(serial_number=f"ONE-{n}") for n in range(10)])
    db.add_all([_raw(f"ONE-{n}") for n in range(10)])
    await db.commit()

    await worker.run_once(get_sessionmaker())

    assert spy.peak == 1
    assert len(await _processed_raw_ids()) == 10


async def test_a_rule_failure_does_not_stop_the_scans_around_it(db, spy, monkeypatch):
    _lanes(monkeypatch, 8)
    rule = StatusRule(name="Boom", trigger_status="rfid_4_into_cage",
                      trigger_match_type="asset")
    rule.actions.append(StatusRuleAction(
        position=1, action_type="set_asset_status",
        params={"status": "not-a-key"}))
    db.add_all([rule, Asset(serial_number="X", status="unknown")])
    db.add_all([Asset(serial_number=f"AROUND-{n}") for n in range(6)])
    fails = _raw("X", status="rfid_4_into_cage")
    db.add(fails)
    await db.commit()
    passes = _raw("X", status="rfid_1_cage_exit")
    around = [_raw(f"AROUND-{n}", status="rfid_2_loading_dock") for n in range(6)]
    db.add_all([passes, *around])
    await db.commit()

    assert await worker.run_once(get_sessionmaker()) is True

    async with get_sessionmaker()() as check:
        raw = (await check.scalars(select(RawScan))).one()
        assert raw.id == fails.id
        assert raw.match_attempted_at is not None
    assert await _processed_raw_ids() == {passes.id, *(s.id for s in around)}


async def test_a_value_the_matcher_raises_on_does_not_stop_the_batch(db, monkeypatch):
    _lanes(monkeypatch, 8)
    odd = _raw("1" * 25)
    db.add(odd)
    db.add_all([Asset(serial_number=f"FINE-{n}") for n in range(5)])
    fine = [_raw(f"FINE-{n}") for n in range(5)]
    db.add_all(fine)
    await db.commit()

    assert await worker.run_once(get_sessionmaker()) is True

    assert await _processed_raw_ids() == {s.id for s in fine}
    async with get_sessionmaker()() as check:
        raw = (await check.scalars(select(RawScan))).one()
        assert raw.id == odd.id
        assert raw.match_attempted_at is not None
        assert raw.match_trace["outcome"] == "error"


async def test_a_scan_whose_planning_fails_once_lands_in_its_assets_lane(db, monkeypatch):
    db.add_all([Asset(serial_number="FLAKY-A"), Asset(serial_number="STEADY-B")])
    first, second, other = _raw("FLAKY-A"), _raw("FLAKY-A"), _raw("STEADY-B")
    for scan in (first, second, other):
        db.add(scan)
        await db.flush()
    await db.commit()
    real = worker.match_scan
    failed: list[str] = []

    async def flaky(session, value, **kwargs):
        if value == "FLAKY-A" and not failed:
            failed.append(value)
            raise RuntimeError("connection dropped")
        return await real(session, value, **kwargs)

    monkeypatch.setattr(worker, "match_scan", flaky)

    groups = await worker.plan_groups(get_sessionmaker(),
                                      [first.id, second.id, other.id], 8)

    assert failed == ["FLAKY-A"]
    assert [first.id, second.id] in groups
    assert [other.id] in groups


async def _build_mixed() -> list[int]:
    """The mixed batch, in arrival order; returns the raw ids in that order."""
    async with get_sessionmaker()() as s:
        a, b = Asset(serial_number="MIX-A", status="unknown"), \
            Asset(serial_number="MIX-B", status="unknown")
        c = Asset(serial_number="MIX-C", status="unknown")
        crate = Container(name="mix-crate")
        s.add_all([a, b, c, crate,
                   Person(first_name="Badge", last_name="Mix", rfid_tag="E280MIX")])
        await s.flush()
        s.add_all([ContainerAsset(container_id=crate.id, asset_id=a.id),
                   ContainerAsset(container_id=crate.id, asset_id=b.id)])
        scans = [
            _raw("MIX-A", status="rfid_1_cage_exit"),
            _raw("MIX-B", status="rfid_4_into_cage"),
            _raw("nobody-1"),
            _raw("MIX-C", status="rfid_4_into_cage"),
            _raw("mix-crate", status="rfid_2_loading_dock"),
            _raw("E280MIX", scan_type="rfid", status="rfid_2_loading_dock"),
            _raw("MIX-A", status="rfid_4_into_cage"),
            _raw("MIX-C", status="rfid_1_cage_exit"),
            _raw("nobody-2"),
            _raw("MIX-B", status="rfid_1_cage_exit"),
        ]
        ids = []
        for scan in scans:   # one at a time so ids follow the list order
            s.add(scan)
            await s.flush()
            ids.append(scan.id)
        await s.commit()
        return ids


async def _snapshot(ids: list[int]):
    pos = {raw_id: n for n, raw_id in enumerate(ids)}
    async with get_sessionmaker()() as s:
        assets = (await s.scalars(select(Asset))).all()
        names = {x.id: x.serial_number for x in assets}
        names |= {x.id: x.name for x in (await s.scalars(select(Container))).all()}
        names |= {x.id: x.rfid_tag for x in (await s.scalars(select(Person))).all()}
        processed = sorted(
            (pos[p.raw_scan_id], p.match_type,
             names[p.asset_id or p.container_id or p.person_id])
            for p in (await s.scalars(select(ProcessedScan))).all())
        raw = sorted((pos[r.id], r.match_attempted_at is not None)
                     for r in (await s.scalars(select(RawScan))).all())
        scan_pos = {p.id: pos[p.raw_scan_id]
                    for p in (await s.scalars(select(ProcessedScan))).all()}
        # The first entry is the match record (with this run's ids); the
        # rest are the actions.
        executions = sorted(
            (scan_pos.get(e.processed_scan_id, -1), e.rule_name, e.conditions_met,
             repr(e.actions_applied[1:]))
            for e in (await s.scalars(select(StatusRuleExecution))).all())
        return ({x.serial_number: x.status for x in assets}, processed, raw,
                executions)


async def test_one_lane_and_eight_lanes_give_the_same_result(db, monkeypatch):
    db.add_all([_status_rule("rfid_1_cage_exit", "rfid_1_cage_exit"),
                _status_rule("rfid_4_into_cage", "rfid_4_into_cage")])
    await db.commit()

    _lanes(monkeypatch, 1)
    ids = await _build_mixed()
    assert await worker.run_once(get_sessionmaker()) is True
    one_lane = await _snapshot(ids)

    async with get_sessionmaker()() as s:
        await s.execute(text(
            "TRUNCATE raw_scans, processed_scans, status_rule_executions, "
            "container_assets, containers, assets CASCADE"))
        await s.execute(text("DELETE FROM people WHERE rfid_tag = 'E280MIX'"))
        await s.commit()

    _lanes(monkeypatch, 8)
    ids = await _build_mixed()
    assert await worker.run_once(get_sessionmaker()) is True
    eight_lanes = await _snapshot(ids)

    assert one_lane == eight_lanes
    statuses, processed, raw, executions = eight_lanes
    assert len(executions) == 6
    assert statuses == {"MIX-A": "rfid_4_into_cage", "MIX-B": "rfid_1_cage_exit",
                        "MIX-C": "rfid_1_cage_exit"}
    assert len(processed) == 8
    assert raw == [(2, True), (8, True)]


async def test_a_failed_container_lookup_runs_the_batch_as_one_group(
        db, spy, monkeypatch, caplog):
    _lanes(monkeypatch, 8)
    caplog.set_level(logging.WARNING, logger="serversherpa.scans.worker")

    async def broken(maker, asset_ids):
        raise RuntimeError("connection dropped")

    monkeypatch.setattr(worker, "_containers_of", broken)
    db.add_all([Asset(serial_number=f"NOLOOK-{n}") for n in range(6)])
    scans = [_raw(f"NOLOOK-{n}") for n in range(6)]
    db.add_all(scans)
    await db.commit()

    assert await worker.run_once(get_sessionmaker()) is True

    assert await _processed_raw_ids() == {s.id for s in scans}
    assert spy.peak == 1
    assert spy.order == sorted(spy.order)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING
                and r.name == "serversherpa.scans.worker"]
    assert len(warnings) == 1
    assert warnings[0].exc_info is not None


async def test_plan_groups_shape(db):
    a, b = Asset(serial_number="PG-A"), Asset(serial_number="PG-B")
    d = Asset(serial_number="PG-D")
    await _contained(db, Container(name="pg-crate"), a, b)
    db.add(d)
    scans = {}
    for key, value in (("A", "PG-A"), ("D", "PG-D"), ("none", "pg-nobody"),
                       ("C", "pg-crate"), ("B", "PG-B"), ("A2", "PG-A")):
        scans[key] = _raw(value)
        db.add(scans[key])
        await db.flush()
    await db.commit()
    i = {k: s.id for k, s in scans.items()}
    shuffled = [i["B"], i["none"], i["A2"], i["C"], i["D"], i["A"]]

    groups = await worker.plan_groups(get_sessionmaker(), shuffled, 4)

    assert sorted(itertools.chain.from_iterable(groups)) == sorted(shuffled)
    assert all(g == sorted(g) for g in groups)
    assert [g[0] for g in groups] == sorted(g[0] for g in groups)
    assert sorted(i[k] for k in ("A", "C", "B", "A2")) in groups
    assert [i["D"]] in groups
    assert [i["none"]] in groups
    assert len(groups) == 3


async def test_retry_sweep_goes_through_the_planner(db, spy, monkeypatch):
    _lanes(monkeypatch, 8)
    monkeypatch.setattr(worker, "RETRY_SWEEP_SECONDS", 0)
    older = _raw("LATE-SN", attempted=datetime.now(UTC) - timedelta(hours=1))
    db.add(older)
    await db.commit()
    db.add(Asset(serial_number="LATE-SN"))
    fresh = _raw("LATE-SN")
    db.add(fresh)
    await db.commit()

    assert await worker.run_once(get_sessionmaker()) is True

    assert await _processed_raw_ids() == {older.id, fresh.id}
    assert spy.calls[older.id][1] <= spy.calls[fresh.id][0]


async def test_fresh_limit_and_sweep_limit_are_separate(db, spy, monkeypatch):
    _lanes(monkeypatch, 8)
    monkeypatch.setattr(worker, "RETRY_SWEEP_SECONDS", 0)
    monkeypatch.setattr(worker, "FRESH_LIMIT", 3)
    monkeypatch.setattr(worker, "BATCH_LIMIT", 1)
    old = datetime.now(UTC) - timedelta(hours=1)
    stamped = [_raw(f"OLD-{n}", attempted=old) for n in range(2)]
    fresh = [_raw(f"NEW-{n}") for n in range(5)]
    db.add_all([*stamped, *fresh])
    await db.commit()

    await worker.run_once(get_sessionmaker())

    handled = set(spy.calls)
    assert len(handled & {s.id for s in fresh}) == 3
    assert len(handled & {s.id for s in stamped}) == 1
    assert len(handled) == 4


async def test_cancel_mid_batch_leaves_nothing_open(db, monkeypatch):
    _lanes(monkeypatch, 8)
    db.add_all([Asset(serial_number=f"CAN-{n}") for n in range(8)])
    db.add_all([_raw(f"CAN-{n}") for n in range(8)])
    await db.commit()

    # Block each scan inside process_raw_scan's own transaction (it holds
    # the raw row FOR UPDATE by then), so cancelling must roll them back.
    lanes: list[asyncio.Task] = []
    never = asyncio.Event()

    async def blocked(*args, **kwargs):
        lanes.append(asyncio.current_task())
        await never.wait()

    monkeypatch.setattr(worker, "apply_rules", blocked)
    task = asyncio.create_task(worker.run_once(get_sessionmaker()))
    for _ in range(200):
        if len(lanes) == 8:
            break
        await asyncio.sleep(0.02)
    assert len(lanes) == 8

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert all(t.done() for t in lanes)

    await dispose_engine()
    async with get_sessionmaker()() as s:
        assert await s.scalar(text(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = "
            "current_database() AND state = 'idle in transaction'")) == 0
        await s.execute(text("SET lock_timeout = '2s'"))
        await s.execute(text("TRUNCATE raw_scans CASCADE"))
        await s.commit()


async def _run_worker_until(pred, timeout: float = 5.0) -> None:
    task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
    try:
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while loop.time() < end and not await pred():
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.3)     # a few idle passes after the work
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def _rate_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records
            if r.name == "serversherpa.scans.worker" and r.levelno == logging.INFO
            and "per second" in r.getMessage()]


async def test_busy_worker_logs_its_rate(db, monkeypatch, caplog):
    _lanes(monkeypatch, 8)
    monkeypatch.setattr(worker, "RATE_LOG_SECONDS", 0)
    caplog.set_level(logging.INFO, logger="serversherpa.scans.worker")

    async def nothing_left():
        return len(await _processed_raw_ids()) == 3

    db.add_all([Asset(serial_number=f"RATE-{n}") for n in range(3)])
    db.add_all([_raw(f"RATE-{n}") for n in range(3)])
    await db.commit()
    await _run_worker_until(nothing_left)

    lines = _rate_lines(caplog)
    assert len(lines) == 1
    assert "3 scans" in lines[0]
    assert "8 lanes" in lines[0]
    online = [r.getMessage() for r in caplog.records if "online" in r.getMessage()]
    assert online and "8 lanes" in online[0]

    caplog.clear()

    async def never():
        return False

    await _run_worker_until(never, timeout=0.3)
    assert _rate_lines(caplog) == []


async def test_the_rate_window_starts_at_the_first_scan(db, monkeypatch, caplog):
    """Idle time before a burst is not counted in the rate."""
    _lanes(monkeypatch, 8)
    monkeypatch.setattr(worker, "RATE_LOG_SECONDS", 1.0)
    caplog.set_level(logging.INFO, logger="serversherpa.scans.worker")
    task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
    try:
        await asyncio.sleep(0.6)            # idle, inside the first second
        burst = time.time()
        db.add_all([Asset(serial_number=f"BURST-{n}") for n in range(3)])
        db.add_all([_raw(f"BURST-{n}") for n in range(3)])
        await db.commit()

        loop = asyncio.get_running_loop()
        end = loop.time() + 5.0
        while loop.time() < end and not _rate_lines(caplog):
            await asyncio.sleep(0.05)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    lines = [r for r in caplog.records if r.name == "serversherpa.scans.worker"
             and "per second" in r.getMessage()]
    assert len(lines) == 1
    assert "3 scans" in lines[0].getMessage()
    # The window opened with the burst, so the line comes a full window later.
    assert lines[0].created - burst >= 0.9


LANE_SAFE_ACTIONS = {
    "set_asset_status", "set_initiative_asset_status", "set_container_status",
    "set_asset_location_from_scan", "set_asset_location_from_initiative",
    "set_initiative_asset_verified", "touch_container_audit", "clear_asset_location",
    "clear_asset_site", "set_asset_location_from_container", "notify",
}


def test_rule_actions_are_the_lane_safe_ones():
    assert set(ACTIONS) == LANE_SAFE_ACTIONS, (
        "A status rule action was added or removed: scans of different assets run at "
        "the same time, so a new action may write only the scan's asset, move row, "
        "container or person (or rows keyed by the rule and that thing), or "
        "plan_groups in scans/worker.py must group by what else it writes.")
