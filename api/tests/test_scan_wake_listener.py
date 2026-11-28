"""The scan-matching worker wakes on `ss_raw_scans` (WakeListener in
scans/wake.py): an idle worker picks a new scan up at once, a missing or
dropped listen connection falls back to polling and is reopened, and the
connection is always released."""

import asyncio
import logging
import time
from types import SimpleNamespace

import asyncpg
import pytest
from sqlalchemy import select, text

from serversherpa.db.models import Asset, RawScan, SystemProcess
from serversherpa.notifications import live
from serversherpa.scans import wake, worker
from serversherpa.status_rules.engine import invalidate_cache
from tests.test_scan_worker import _raw


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    invalidate_cache()
    monkeypatch.setattr(worker, "_last_sweep", None)
    yield
    invalidate_cache()


@pytest.fixture
def clock(monkeypatch):
    """A clock the test moves by hand, read by wake.py as wake.time.monotonic.
    Only wake.py's `time` is replaced: patching time.monotonic itself would
    also stop the event loop's own clock."""
    now = [time.monotonic()]
    monkeypatch.setattr(wake, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


@pytest.fixture
async def listener():
    lst = wake.WakeListener()
    try:
        yield lst
    finally:
        await lst.close()


def _count_passes(monkeypatch) -> list[bool]:
    """Wrap the real run_once so the test can see each pass and its result."""
    passes: list[bool] = []
    real = worker.run_once

    async def counting(maker):
        worked = await real(maker)
        passes.append(worked)
        return worked

    monkeypatch.setattr(worker, "run_once", counting)
    return passes


async def _until(pred, timeout: float, step: float = 0.02) -> bool:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if await pred():
            return True
        await asyncio.sleep(step)
    return await pred()


async def _stop(task):
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def _raw_left(db) -> int:
    db.expire_all()
    return len((await db.scalars(select(RawScan))).all())


async def test_idle_worker_processes_a_new_scan_without_waiting_for_the_poll(db, monkeypatch):
    passes = _count_passes(monkeypatch)
    task = asyncio.create_task(worker.run_forever(poll_seconds=30))
    try:
        async def ready():
            row = await db.scalar(select(SystemProcess).where(
                SystemProcess.name == "scan-matching-worker"))
            return row is not None and False in passes
        assert await _until(ready, 5.0)
        idle_passes = len(passes)

        db.add_all([Asset(serial_number="WAKE-1"), _raw("WAKE-1")])
        await wake.signal_raw_scans(db)
        await db.commit()

        async def processed():
            return await _raw_left(db) == 0
        assert await _until(processed, 5.0)   # the poll is 30 s
        assert len(passes) > idle_passes      # woken, not a 30 s poll
    finally:
        await _stop(task)


async def test_signal_between_pass_and_wait_is_kept():
    lst = wake.WakeListener()
    lst.clear()
    lst._on_notify(None, 1, wake.CHANNEL, "")       # arrives during the pass
    t0 = time.perf_counter()
    assert await lst.wait(5) is True
    assert time.perf_counter() - t0 < 0.2

    lst._on_notify(None, 1, wake.CHANNEL, "")
    lst.clear()
    assert await lst.wait(0.1) is False


async def test_scan_saved_before_listen_is_not_left_waiting(db, listener):
    assert await listener.ensure() is True
    t0 = time.perf_counter()
    assert await listener.wait(5) is True
    assert time.perf_counter() - t0 < 0.2


async def test_no_listener_still_processes_by_polling(db, monkeypatch, caplog):
    real = live.connect_raw

    async def refuse(suffix="-inbox"):
        if suffix != "-wake":       # the worker's lock connection still opens
            return await real(suffix)
        raise OSError("connection refused")

    monkeypatch.setattr(live, "connect_raw", refuse)
    db.add_all([Asset(serial_number="POLL-1"), _raw("POLL-1")])
    await db.commit()

    with caplog.at_level(logging.INFO, logger="serversherpa.scans.wake"):
        task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
        try:
            async def processed():
                return await _raw_left(db) == 0
            assert await _until(processed, 5.0)
            await asyncio.sleep(0.3)                # several more idle passes
        finally:
            await _stop(task)

    warnings = [r for r in caplog.records
                if r.name == "serversherpa.scans.wake" and r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "wake-up" in warnings[0].getMessage()


async def test_a_dropped_listener_is_replaced(db, monkeypatch, clock, listener):
    attempts: list[str] = []
    real = live.connect_raw

    async def counting(suffix="-inbox"):
        attempts.append(suffix)
        return await real(suffix)

    monkeypatch.setattr(live, "connect_raw", counting)

    assert await listener.ensure() is True
    assert attempts == ["-wake"]
    listener._conn.terminate()
    listener.clear()

    clock[0] += 5
    assert await listener.ensure() is False
    assert listener.connected is False
    assert attempts == ["-wake"]                    # too soon to retry

    clock[0] += 31
    assert await listener.ensure() is True
    assert attempts == ["-wake", "-wake"]
    assert await listener.wait(0.1) is True         # event set on reconnect


async def test_health_check_notices_a_dead_connection(db, monkeypatch, clock, listener):
    assert await listener.ensure() is True

    async def dead(self, *args, **kwargs):
        raise ConnectionResetError("half-open socket")

    clock[0] += 16
    # Patched only for the one ensure() call: Connection has __slots__, so
    # the method is replaced on the class while nothing else runs.
    with monkeypatch.context() as m:
        m.setattr(asyncpg.connection.Connection, "execute", dead)
        assert await listener.ensure() is False
    assert listener.connected is False


async def test_close_is_safe_twice_and_releases_the_connection(db):
    lst = wake.WakeListener()
    assert await lst.ensure() is True
    # This listener's own backend: other processes on the same server (the
    # dev worker, other worktrees' suites) hold "-wake" connections too.
    pid = lst._conn.get_server_pid()
    await lst.close()
    assert lst.connected is False

    async def gone():
        n = await db.scalar(text(
            "SELECT count(*) FROM pg_stat_activity WHERE pid = :pid"), {"pid": pid})
        return n == 0
    assert await _until(gone, 2.0)
    await lst.close()


async def test_paused_worker_ignores_signals(db, monkeypatch):
    calls: list[int] = []

    async def fake_run_once(maker):
        calls.append(1)
        return False

    async def paused(maker, state):
        return True

    # The paused branch sleeps: it never waits on the wake-up event, so a
    # signal cannot end its wait early.
    waits: list[float] = []
    real_wait = wake.WakeListener.wait

    async def spying_wait(self, timeout):
        waits.append(timeout)
        return await real_wait(self, timeout)

    monkeypatch.setattr(worker, "run_once", fake_run_once)
    monkeypatch.setattr("serversherpa.system.admin_config.poll_workers_paused", paused)
    monkeypatch.setattr(wake.WakeListener, "wait", spying_wait)

    task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
    try:
        await asyncio.sleep(0.2)
        for _ in range(3):
            await wake.signal_raw_scans(db)
            await db.commit()
            await asyncio.sleep(0.1)
        assert calls == []
        assert waits == []
    finally:
        await _stop(task)
