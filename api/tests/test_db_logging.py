"""DB log handler: batching, level threshold, recursion guard, bounds."""

import logging
import time

import pytest
from sqlalchemy import create_engine, select, text

from serversherpa.config import get_settings
from serversherpa.db.models import LogEntry, SystemConfig
from serversherpa.system import db_logging
from serversherpa.system.db_logging import DbLogHandler


def _wait_for(check, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(0.05)
    return check()


def _count(process):
    engine = create_engine(get_settings().sync_database_url)
    with engine.connect() as conn:
        n = conn.execute(
            text("SELECT count(*) FROM log_entries WHERE process = :p"),
            {"p": process}).scalar()
    engine.dispose()
    return n


@pytest.fixture
def logger_levels():
    """Puts back every logger level a test changes. For each test that calls install(), which
    sets the root to DEBUG and holds noisy libraries at WARNING for the whole process."""
    def levels() -> dict[str | None, int]:
        known = logging.Logger.manager.loggerDict.items()
        return {None: logging.getLogger().level,               # None is the root
                **{name: logger.level for name, logger in list(known)
                   if isinstance(logger, logging.Logger)}}

    before = levels()
    yield
    for name, level in levels().items():
        if level != before.get(name, logging.NOTSET):          # absent: it was made since
            logging.getLogger(name).setLevel(before.get(name, logging.NOTSET))


async def test_records_land_in_batches(db):
    handler = DbLogHandler("t-batch", flush_seconds=0.1)
    logger = logging.getLogger("serversherpa.test.batch")
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    try:
        logger.info("hello %s", "world")
        try:
            raise ValueError("boom")
        except ValueError:
            logger.exception("it broke")
        assert _wait_for(lambda: _count("t-batch") == 2)
    finally:
        logger.removeHandler(handler)
        handler.close()
    rows = (await db.scalars(select(LogEntry).where(
        LogEntry.process == "t-batch").order_by(LogEntry.id))).all()
    assert rows[0].message == "hello world"
    assert rows[0].level == "INFO" and rows[0].levelno == 20
    assert rows[0].logger == "serversherpa.test.batch"
    assert "ValueError: boom" in rows[1].message      # traceback included
    assert rows[1].level == "ERROR"


async def test_min_level_filters(db):
    # config seeds min_level INFO — DEBUG records must not land
    handler = DbLogHandler("t-level", flush_seconds=0.1)
    logger = logging.getLogger("serversherpa.test.level")
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    try:
        logger.debug("too quiet")
        logger.warning("loud enough")
        assert _wait_for(lambda: _count("t-level") == 1)
        time.sleep(0.3)
        assert _count("t-level") == 1
    finally:
        logger.removeHandler(handler)
        handler.close()


async def test_flush_errors_never_recurse(db, monkeypatch):
    handler = DbLogHandler("t-recurse", flush_seconds=0.1)
    monkeypatch.setattr(handler, "_write_batch",
                        lambda rows: (_ for _ in ()).throw(RuntimeError("db down")))
    logger = logging.getLogger("serversherpa.test.recurse")
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    try:
        logger.error("during outage")
        time.sleep(0.4)                     # give the flusher time to fail
        assert _count("t-recurse") == 0     # nothing landed, nothing crashed
    finally:
        logger.removeHandler(handler)
        handler.close()


async def test_bounded_queue_drops_oldest(db):
    handler = DbLogHandler("t-bound", queue_size=5, flush_seconds=60.0)
    logger = logging.getLogger("serversherpa.test.bound")
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    try:
        for i in range(20):
            logger.info("msg %d", i)
        # force one flush now by closing (close drains the queue)
    finally:
        logger.removeHandler(handler)
        handler.close()
    rows = _wait_for(lambda: _count("t-bound") == 5) and None
    engine = create_engine(get_settings().sync_database_url)
    with engine.connect() as conn:
        msgs = [r[0] for r in conn.execute(text(
            "SELECT message FROM log_entries WHERE process = 't-bound' "
            "ORDER BY id"))]
    engine.dispose()
    assert len(msgs) == 5
    assert msgs[-1] == "msg 19"             # newest kept, oldest dropped


async def test_close_detaches_from_root_and_registry(db, logger_levels):
    import logging as _logging

    from serversherpa.system import db_logging
    handler = db_logging.install("t-close-detach")
    assert handler in _logging.getLogger().handlers
    handler.close()
    assert handler not in _logging.getLogger().handlers
    assert "t-close-detach" not in db_logging._installed


async def test_reinstall_after_close_returns_live_handler(db, logger_levels):
    from serversherpa.system import db_logging
    first = db_logging.install("t-reinstall")
    first.close()
    second = db_logging.install("t-reinstall")
    try:
        assert second is not first
        assert second._thread.is_alive()
    finally:
        second.close()


async def test_close_drains_every_pending_batch(db):
    handler = DbLogHandler("t-drain", batch_size=3, flush_seconds=60.0)
    logger = logging.getLogger("serversherpa.test.drain")
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    try:
        for i in range(10):
            logger.info("drain %d", i)
    finally:
        logger.removeHandler(handler)
        handler.close()          # must flush all 4 batches, not just one
    assert _count("t-drain") == 10


async def _set_min_level(db, level):
    row = await db.get(SystemConfig, "logging")
    row.data = {**row.data, "min_level": level}
    await db.commit()


async def test_records_below_the_level_never_enter_the_queue(db, monkeypatch):
    handler = DbLogHandler("t-flood", queue_size=5, flush_seconds=60.0)
    formatted = []
    plain = handler.format
    monkeypatch.setattr(handler, "format", lambda record: (
        formatted.append(record.levelname), plain(record))[1])
    logger = logging.getLogger("serversherpa.test.flood")
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    try:
        logger.error("real error")
        for i in range(50):
            logger.debug("noise %d", i)
        queued = [row["message"] for row in list(handler._queue.queue)]
        assert queued == ["real error"]
        assert formatted == ["ERROR"]
    finally:
        logger.removeHandler(handler)
        handler.close()


async def test_debug_level_still_records_debug(db):
    await _set_min_level(db, "DEBUG")
    handler = DbLogHandler("t-debug", flush_seconds=0.05)
    logger = logging.getLogger("serversherpa.test.debug")
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    try:
        # INFO until the flusher's first read of the config
        assert _wait_for(lambda: handler._min_levelno == logging.DEBUG)
        logger.debug("wanted detail")
        assert _wait_for(lambda: _count("t-debug") == 1)
    finally:
        logger.removeHandler(handler)
        handler.close()


async def test_raised_level_filters_records_already_queued(db):
    await _set_min_level(db, "ERROR")
    handler = DbLogHandler("t-raised", flush_seconds=60.0)
    logger = logging.getLogger("serversherpa.test.raised")
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    try:
        logger.info("queued before the level was read")
        assert handler._queue.qsize() == 1
    finally:
        logger.removeHandler(handler)
        handler.close()          # reads the config, then drains
    assert _count("t-raised") == 0


async def test_install_quiets_the_storage_client(db, logger_levels):
    quieted = ("botocore", "boto3", "s3transfer", "urllib3")
    for name in quieted:
        logging.getLogger(name).setLevel(logging.NOTSET)
    handler = db_logging.install("t-quiet")
    try:
        for name in quieted:
            assert logging.getLogger(name).level == logging.WARNING
        # the loggers that wrote the noise stay quiet under a DEBUG root
        assert logging.getLogger().level == logging.DEBUG
        for child in ("botocore.auth", "urllib3.connectionpool",
                      "s3transfer.utils", "boto3.resources.action"):
            assert not logging.getLogger(child).isEnabledFor(logging.INFO)
            assert logging.getLogger(child).isEnabledFor(logging.WARNING)
    finally:
        handler.close()
