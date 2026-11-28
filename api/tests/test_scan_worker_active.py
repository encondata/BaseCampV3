"""Only one scan-matching worker works at a time (scans/active.py): the one
holding the advisory lock claims scans, any other stands by, a worker that
loses its lock connection stops claiming, and the lock is freed when the
worker stops. Every test that starts run_forever cancels and awaits it, and
every lock connection a test opens is closed: a leaked lock would make the
next test's worker stand by."""

import asyncio
import contextlib
import itertools
import logging

import pytest
from sqlalchemy import select, text

from serversherpa.db.engine import get_sessionmaker
from serversherpa.db.models import Asset, ProcessedScan
from serversherpa.notifications import live
from serversherpa.scans import active, worker
from serversherpa.status_rules.engine import invalidate_cache
from tests.test_scan_wake_listener import _raw_left, _stop, _until
from tests.test_scan_worker import _raw

LOG = "serversherpa.scans.worker"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    invalidate_cache()
    monkeypatch.setattr(worker, "_last_sweep", None)
    yield
    invalidate_cache()


@contextlib.asynccontextmanager
async def _holding():
    """The test's own connection, holding the scan worker's lock."""
    conn = await live.connect_raw("-test-lock")
    try:
        assert await conn.fetchval("SELECT pg_try_advisory_lock($1)", active.LOCK_KEY)
        yield conn
    finally:
        await conn.close()


async def _try_lock() -> bool:
    """Can a fresh connection take the lock right now? Closed at once."""
    conn = await live.connect_raw("-test-lock")
    try:
        return await conn.fetchval("SELECT pg_try_advisory_lock($1)", active.LOCK_KEY)
    finally:
        await conn.close()


def _locks(monkeypatch) -> list[active.ActiveLock]:
    """Every ActiveLock run_forever makes, so a test can see its connection."""
    made: list[active.ActiveLock] = []

    class Recording(active.ActiveLock):
        def __init__(self) -> None:
            super().__init__()
            made.append(self)

    monkeypatch.setattr(active, "ActiveLock", Recording)
    return made


def _count_calls(monkeypatch, *, real: bool) -> list[int]:
    calls: list[int] = []
    original = worker.run_once

    async def counting(maker):
        calls.append(1)
        return await original(maker) if real else False

    monkeypatch.setattr(worker, "run_once", counting)
    return calls


def _lines(caplog, word: str) -> list[str]:
    return [r.getMessage() for r in caplog.records
            if r.name == LOG and r.levelno == logging.INFO and word in r.getMessage()]


async def _pid_alive(db, pid: int) -> bool:
    return await db.scalar(text(
        "SELECT count(*) FROM pg_stat_activity WHERE pid = :pid"), {"pid": pid}) == 1


async def _held(made) -> bool:
    return bool(made) and made[0].held


async def test_only_the_lock_holder_claims(db, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=LOG)
    calls = _count_calls(monkeypatch, real=True)
    db.add_all([Asset(serial_number=f"HOLD-{n}") for n in range(3)])
    db.add_all([_raw(f"HOLD-{n}") for n in range(3)])
    await db.commit()

    task = None
    try:
        async with _holding():
            task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
            await asyncio.sleep(0.5)
            assert calls == []
            assert await _raw_left(db) == 3
            assert len(_lines(caplog, "standby")) == 1
            assert _lines(caplog, "active") == []

        async def processed():
            return await _raw_left(db) == 0
        assert await _until(processed, 5.0)
        assert len(_lines(caplog, "active")) == 1
        assert len(_lines(caplog, "standby")) == 1
    finally:
        if task is not None:
            await _stop(task)


async def test_two_workers_never_run_a_pass_together(db, monkeypatch):
    made = _locks(monkeypatch)
    passes: list[tuple[float, float]] = []
    real = worker.run_once

    async def timed(maker):
        loop = asyncio.get_running_loop()
        start = loop.time()
        try:
            return await real(maker)
        finally:
            passes.append((start, loop.time()))

    monkeypatch.setattr(worker, "run_once", timed)
    db.add_all([Asset(serial_number=f"TWO-{n}") for n in range(30)])
    db.add_all([_raw(f"TWO-{n}") for n in range(30)])
    await db.commit()

    tasks = [asyncio.create_task(worker.run_forever(poll_seconds=0.05)) for _ in range(2)]
    try:
        async def processed():
            return await _raw_left(db) == 0
        assert await _until(processed, 10.0)
        await asyncio.sleep(0.3)        # idle passes after the work
    finally:
        for task in tasks:
            await _stop(task)

    assert len(made) == 2 and made[0] is not made[1]
    assert len(passes) > 1
    ordered = sorted(passes)
    for before, after in itertools.pairwise(ordered):
        assert before[1] <= after[0], "two scan worker passes overlapped"
    async with get_sessionmaker()() as s:
        raw_ids = (await s.scalars(select(ProcessedScan.raw_scan_id))).all()
    assert len(raw_ids) == 30
    assert len(set(raw_ids)) == 30


async def test_a_worker_that_loses_its_lock_connection_stops_claiming(
        db, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=LOG)
    made = _locks(monkeypatch)
    calls = _count_calls(monkeypatch, real=False)
    conn = await live.connect_raw("-test-lock")
    real = live.connect_raw
    taken = asyncio.Event()
    taken.set()

    async def after_the_test(suffix="-inbox"):
        # A local reconnect beats pg_terminate_backend's own wait, so the
        # worker's next lock connection waits until the test holds the lock.
        if suffix == "-lock":
            await taken.wait()
        return await real(suffix)

    monkeypatch.setattr(live, "connect_raw", after_the_test)
    task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
    try:
        async def working():
            return await _held(made) and len(calls) > 0
        assert await _until(working, 5.0)
        pid = made[0]._conn.get_server_pid()

        taken.clear()
        at_kill = len(calls)
        assert await conn.fetchval("SELECT pg_terminate_backend($1, 5000)", pid)

        async def test_holds():
            return await conn.fetchval("SELECT pg_try_advisory_lock($1)", active.LOCK_KEY)
        assert await _until(test_holds, 5.0)
        taken.set()

        async def standing_by():
            return len(_lines(caplog, "standby")) == 1
        assert await _until(standing_by, 5.0)
        after = len(calls)
        assert after - at_kill <= 1        # at most the pass already under way
        await asyncio.sleep(0.5)
        assert len(calls) == after
        assert made[0].held is False
    finally:
        taken.set()
        await _stop(task)
        await conn.close()


async def test_the_lock_is_released_when_the_worker_stops(db, monkeypatch):
    made = _locks(monkeypatch)
    _count_calls(monkeypatch, real=False)
    task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
    try:
        async def held():
            return await _held(made)
        assert await _until(held, 5.0)
        pid = made[0]._conn.get_server_pid()
    finally:
        await _stop(task)

    async def gone():
        return not await _pid_alive(db, pid)
    assert await _until(gone, 2.0)
    assert await _try_lock() is True
    assert made[0].held is False


async def test_acquire_never_raises(monkeypatch):
    async def refuse(suffix="-inbox"):
        raise OSError("connection refused")

    monkeypatch.setattr(live, "connect_raw", refuse)
    lock = active.ActiveLock()
    assert await lock.acquire() is False
    assert lock.held is False
    assert await lock.check() is False
    await lock.release()


async def test_a_paused_worker_keeps_the_lock(db, monkeypatch):
    made = _locks(monkeypatch)
    calls = _count_calls(monkeypatch, real=False)
    state = {"paused": False}

    async def paused(maker, check_state):
        return state["paused"]

    monkeypatch.setattr("serversherpa.system.admin_config.poll_workers_paused", paused)
    task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
    try:
        async def working():
            return await _held(made) and len(calls) > 0
        assert await _until(working, 5.0)
        pid = made[0]._conn.get_server_pid()

        state["paused"] = True
        await asyncio.sleep(0.3)
        assert made[0].held is True
        assert await _pid_alive(db, pid)
        assert await _try_lock() is False
    finally:
        await _stop(task)


async def test_once_does_not_take_the_lock(db, monkeypatch):
    attempts: list[str] = []
    real = live.connect_raw

    async def counting(suffix="-inbox"):
        attempts.append(suffix)
        return await real(suffix)

    db.add_all([Asset(serial_number="ONCE-1"), _raw("ONCE-1")])
    await db.commit()

    async with _holding():
        monkeypatch.setattr(live, "connect_raw", counting)
        assert await worker.run_once(get_sessionmaker()) is True
    assert await _raw_left(db) == 0
    assert "-lock" not in attempts


def _count_connects(monkeypatch, *, refuse: dict | None = None) -> list[str]:
    """Count connect_raw calls by suffix; refuse["lock"] True refuses -lock."""
    attempts: list[str] = []
    real = live.connect_raw

    async def counting(suffix="-inbox"):
        attempts.append(suffix)
        if suffix == "-lock" and refuse is not None and refuse["lock"]:
            raise OSError("connection refused")
        return await real(suffix)

    monkeypatch.setattr(live, "connect_raw", counting)
    return attempts


ACTIVE_LOG = "serversherpa.scans.active"


def _active_records(caplog, level: int) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == ACTIVE_LOG and r.levelno == level]


async def test_a_standby_keeps_one_connection(db, monkeypatch):
    attempts = _count_connects(monkeypatch)
    lock = active.ActiveLock()
    try:
        async with _holding():
            for _ in range(3):
                assert await lock.acquire() is False
            assert attempts.count("-lock") == 1
            assert lock.reason == "taken"
            assert lock.held is False
            pid = lock._conn.get_server_pid()

        async def taken_over():
            return await lock.acquire()
        assert await _until(taken_over, 5.0)
        assert lock._conn.get_server_pid() == pid
        assert attempts.count("-lock") == 1
        assert lock.reason == "held"
    finally:
        await lock.release()


async def test_an_unreachable_lock_connection_warns_once_and_recovers(
        db, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=ACTIVE_LOG)
    refuse = {"lock": True}
    _count_connects(monkeypatch, refuse=refuse)
    lock = active.ActiveLock()
    try:
        for _ in range(3):
            assert await lock.acquire() is False
        assert lock.reason == "unreachable"
        warnings = _active_records(caplog, logging.WARNING)
        assert len(warnings) == 1
        assert "processes no scans" in warnings[0].getMessage()
        assert _active_records(caplog, logging.INFO) == []

        refuse["lock"] = False
        assert await lock.acquire() is True
        assert lock.reason == "held"
        infos = _active_records(caplog, logging.INFO)
        assert len(infos) == 1
        assert "open again" in infos[0].getMessage()
        assert len(_active_records(caplog, logging.WARNING)) == 1
    finally:
        await lock.release()


async def test_a_failed_try_query_drops_the_connection(db, monkeypatch):
    import asyncpg

    attempts = _count_connects(monkeypatch)
    lock = active.ActiveLock()
    pids: list[int] = []
    real_fetchval = asyncpg.connection.Connection.fetchval

    async def broken(self, *args, **kwargs):
        pids.append(self.get_server_pid())
        raise ConnectionResetError("half-open socket")

    try:
        # Patched only for this one acquire(): Connection has __slots__, so
        # the method is replaced on the class while nothing else runs.
        with monkeypatch.context() as m:
            m.setattr(asyncpg.connection.Connection, "fetchval", broken)
            assert await lock.acquire() is False
        assert asyncpg.connection.Connection.fetchval is real_fetchval
        assert lock.reason == "unreachable"
        assert lock._conn is None

        async def gone():
            return not await _pid_alive(db, pids[0])
        assert await _until(gone, 2.0)

        assert await lock.acquire() is True
        assert attempts.count("-lock") == 2
        assert lock._conn.get_server_pid() != pids[0]
    finally:
        await lock.release()


async def test_the_worker_says_why_it_stands_by(db, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=LOG)
    caplog.set_level(logging.INFO, logger=ACTIVE_LOG)
    made = _locks(monkeypatch)
    calls = _count_calls(monkeypatch, real=False)
    refuse = {"lock": False}
    _count_connects(monkeypatch, refuse=refuse)

    # Another scan worker holds the lock.
    async with _holding():
        task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
        try:
            async def has_conn():
                return bool(made) and made[0]._conn is not None
            assert await _until(has_conn, 5.0)
            pid = made[0]._conn.get_server_pid()
            await asyncio.sleep(0.4)
        finally:
            await _stop(task)
    assert calls == []
    standby = _lines(caplog, "standby")
    assert standby and all("another scan worker holds the lock" in m for m in standby)
    assert _lines(caplog, "cannot be opened") == []

    # A standby's connection is closed when the worker stops, too.
    async def gone():
        return not await _pid_alive(db, pid)
    assert await _until(gone, 2.0)

    # The lock connection cannot be opened.
    caplog.clear()
    refuse["lock"] = True
    task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
    try:
        await asyncio.sleep(0.4)
    finally:
        await _stop(task)
    assert calls == []
    standby = _lines(caplog, "standby")
    assert len(standby) == 1
    assert "lock connection cannot be opened" in standby[0]
    assert "another scan worker" not in standby[0]
    warnings = _active_records(caplog, logging.WARNING)
    assert len(warnings) == 1
    assert "processes no scans" in warnings[0].getMessage()
