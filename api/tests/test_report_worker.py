"""report-worker: claim → build → upload → attach → notify, plus every
failure path, runs whose worker stopped (re-queued, then failed after three
tries), pause, and the loop surviving DB blips. The module's build is faked
so no Node/WeasyPrint is needed, except where a test says so."""

import asyncio
import logging
import multiprocessing
import re
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.db.engine import get_sessionmaker
from serversherpa.db.models import (
    Asset, Attachment, AuditLog, Initiative, InitiativeAsset, Notification, Person,
    ProcessedScan, ReportDefinition, ReportRun, SystemProcess,
)
from serversherpa.reports import worker
from serversherpa.reports.jobs import (
    MAX_ATTEMPTS, STALE_MINUTES, RecoveredRuns, claim_next, recover_stale,
)
from serversherpa.reports.registry import ReportResult
from serversherpa.services.storage import get_object, list_keys
from tests.test_report_child_pdf import HANG_SECONDS, _gone, time_passes

ALL_ON = {"summary": True, "assets_by_source": True, "assets_by_destination": True,
          "size_weight": True, "rail_usage": True, "collisions": True,
          "source_racks": True, "destination_racks": True}


async def _run(db, *, notify=False, status="queued", started_at=None,
               report_type="move_report", definition_name="Move Report",
               options=None, with_initiative=True):
    # ReportDefinition.name has a live-unique index (report_definitions_name_live_idx)
    # — reuse the row across calls within a test instead of inserting a duplicate.
    options = ALL_ON if options is None else options
    person = Person(first_name="Rae", last_name="Requester")
    d = await db.scalar(select(ReportDefinition).where(ReportDefinition.name == definition_name))
    if d is None:
        d = ReportDefinition(name=definition_name, report_type=report_type, options=options,
                             is_system=True)
        db.add(d)
    ini = Initiative(name="NAP11", initiative_type="move", status="planned") if with_initiative else None
    db.add_all([person] + ([ini] if ini is not None else []))
    await db.flush()
    run = ReportRun(definition_id=d.id, report_type=report_type,
                    initiative_id=ini.id if ini is not None else None,
                    options=options, requested_by=person.id, requested_rank=40, notify=notify,
                    status=status, started_at=started_at)
    db.add(run)
    await db.commit()
    return run.id, person.id, (ini.id if ini is not None else None)


class FakeModule:
    report_type = "move_report"

    def __init__(self, *, fail: Exception | None = None, slow: float = 0):
        self.fail, self.slow = fail, slow

    def default_options(self):
        return ALL_ON

    def validate_options(self, o):
        return {**ALL_ON, **o}

    async def build(self, db, run, *, renderer=None):
        if self.slow:
            await asyncio.sleep(self.slow)
        if self.fail:
            raise self.fail
        return ReportResult(content=b"%PDF-1.4 fake",
                            filename="Move Report - NAP11 - 2026-09-09 1200.pdf")


class DbErrorModule(FakeModule):
    """Builds by poisoning the build session's transaction — the shape of a
    real bad query inside a report module."""

    async def build(self, db, run, *, renderer=None):
        await db.execute(text("SELECT * FROM table_that_does_not_exist"))
        raise AssertionError("unreachable")             # pragma: no cover


async def test_claim_next_oldest_first_and_counts_the_try(db):
    r1, *_ = await _run(db)
    r2, *_ = await _run(db)
    claimed = await claim_next(db)
    assert claimed.id == r1 and claimed.status == "running" and claimed.started_at is not None
    assert claimed.attempts == 1
    assert (await claim_next(db)).id == r2
    assert await claim_next(db) is None


# ── a worker that stopped mid-run ────────────────────────────────────

GAVE_UP = ("The report worker stopped 3 times while making this report. Try fewer sections, "
           "or ask a developer to look at the log.")


async def _row(db, run_id) -> ReportRun:
    return await db.scalar(select(ReportRun).where(ReportRun.id == run_id)
                           .execution_options(populate_existing=True))


async def _crash(db, run_id) -> None:
    """A worker claims the run and stops; nobody hears of it for a while."""
    async with get_sessionmaker()() as session:
        claimed = await claim_next(session)
        assert claimed is not None and claimed.id == run_id
    row = await _row(db, run_id)
    row.started_at = datetime.now(UTC) - timedelta(minutes=STALE_MINUTES + 1)
    await db.commit()


async def test_first_crash_is_retried(db, monkeypatch):
    run_id, person_id, _ = await _run(db, notify=True)
    await _crash(db, run_id)
    assert await recover_stale(db) == RecoveredRuns(requeued=[run_id], failed=[])
    run = await _row(db, run_id)
    assert (run.status, run.started_at, run.attempts, run.error) == ("queued", None, 1, None)
    # and the second try finishes it
    monkeypatch.setattr(worker, "get_module", lambda t: FakeModule())
    assert await worker.run_once(get_sessionmaker()) is True
    run = await _row(db, run_id)
    assert (run.status, run.attempts, run.error) == ("completed", 2, None)
    n = await db.scalar(select(Notification).where(Notification.person_id == person_id))
    assert n.kind == "report_ready"


async def test_run_that_keeps_crashing_is_failed_after_three_tries(db):
    run_id, *_ = await _run(db)
    for _ in range(MAX_ATTEMPTS - 1):
        await _crash(db, run_id)
        assert await recover_stale(db) == RecoveredRuns(requeued=[run_id], failed=[])
    await _crash(db, run_id)
    assert await recover_stale(db) == RecoveredRuns(requeued=[], failed=[run_id])
    run = await _row(db, run_id)
    assert (run.status, run.attempts, run.error) == ("failed", 3, GAVE_UP)
    assert run.finished_at is not None
    # it is over: nothing to claim, and nothing to recover
    assert await claim_next(db) is None
    assert await recover_stale(db) == RecoveredRuns(requeued=[], failed=[])


async def test_each_stale_run_is_judged_by_itself(db):
    """Two copies of the worker share the table: the run the other copy is
    on now is left alone, however many tries it has had."""
    old = datetime.now(UTC) - timedelta(minutes=STALE_MINUTES + 1)
    spent, *_ = await _run(db, status="running", started_at=old)
    first, *_ = await _run(db, status="running", started_at=old)
    fresh, *_ = await _run(db, status="running", started_at=datetime.now(UTC))
    for run_id, attempts in ((spent, 3), (first, 1), (fresh, 3)):
        (await _row(db, run_id)).attempts = attempts
    await db.commit()
    assert await recover_stale(db) == RecoveredRuns(requeued=[first], failed=[spent])
    assert (await _row(db, fresh)).status == "running"


async def _spend(db, **kw):
    """A run on its third try whose worker stopped."""
    run_id, person_id, _ = await _run(
        db, status="running",
        started_at=datetime.now(UTC) - timedelta(minutes=STALE_MINUTES + 1), **kw)
    (await _row(db, run_id)).attempts = MAX_ATTEMPTS
    await db.commit()
    return run_id, person_id


async def test_a_run_given_up_on_tells_the_person_who_asked(db, caplog):
    run_id, person_id = await _spend(db, notify=True)
    quiet, _ = await _spend(db, notify=False)
    state = {"failed": False}
    with caplog.at_level(logging.WARNING, logger="serversherpa.reports.worker"):
        await worker._sweep_stale(get_sessionmaker(), state)
        await worker._sweep_stale(get_sessionmaker(), state)            # told once
    assert {(await _row(db, r)).status for r in (run_id, quiet)} == {"failed"}
    [n] = (await db.scalars(select(Notification))).all()
    assert (n.person_id, n.kind, n.title, n.body) == (
        person_id, "report_failed", "Move Report failed", GAVE_UP)
    assert n.link == f"/reports?tab=history&run={run_id}" and n.payload == {"run_id": str(run_id)}
    # the log names both, for the developer the message sends them to
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert str(run_id) in logged and str(quiet) in logged


async def test_a_learning_run_given_up_on_with_learning_off_tells_nobody(db, learning_off):
    run_id, _ = await _spend(db, notify=True, report_type="learning_compliance",
                             definition_name="Learning compliance", options={},
                             with_initiative=False)
    await worker._sweep_stale(get_sessionmaker(), {"failed": False})
    assert (await _row(db, run_id)).status == "failed"
    assert await db.scalar(select(Notification)) is None


async def test_a_failed_notice_does_not_stop_the_sweep(db, monkeypatch, caplog):
    run_id, _ = await _spend(db, notify=True)

    async def boom(*args, **kwargs):
        raise RuntimeError("inbox down")

    monkeypatch.setattr(worker, "notify", boom)
    state = {"failed": False}
    with caplog.at_level(logging.WARNING, logger="serversherpa.reports.worker"):
        await worker._sweep_stale(get_sessionmaker(), state)
    assert (await _row(db, run_id)).status == "failed" and state == {"failed": False}
    assert any(str(run_id) in r.getMessage() and "inbox" in r.getMessage()
               for r in caplog.records)


class LateModule(FakeModule):
    """A build that ends (well or badly) only after the other copy of the
    worker has taken the run for abandoned."""

    def __init__(self, meanwhile, **kw):
        super().__init__(**kw)
        self.meanwhile = meanwhile

    async def build(self, db, run, *, renderer=None):
        await self.meanwhile(run.id)
        return await super().build(db, run, renderer=renderer)


@pytest.mark.parametrize("ending", ["completed", "failed"])
@pytest.mark.parametrize("newer", ["given up on", "queued again", "claimed again"])
async def test_a_run_that_ends_late_leaves_the_newer_state(db, monkeypatch, caplog, ending, newer):
    async def meanwhile(run_id):
        row = await _row(db, run_id)
        row.started_at = datetime.now(UTC) - timedelta(minutes=STALE_MINUTES + 1)
        if newer == "given up on":
            row.attempts = MAX_ATTEMPTS
        await db.commit()
        await worker._sweep_stale(get_sessionmaker(), {"failed": False})
        if newer == "claimed again":
            async with get_sessionmaker()() as other:
                assert (await claim_next(other)).id == run_id

    late = LateModule(meanwhile, fail=RuntimeError("late") if ending == "failed" else None)
    monkeypatch.setattr(worker, "get_module", lambda t: late)
    run_id, _, ini_id = await _run(db, notify=True)
    with caplog.at_level(logging.WARNING, logger="serversherpa.reports.worker"):
        assert await worker.run_once(get_sessionmaker()) is True
    run = await _row(db, run_id)
    want = {"given up on": ("failed", 3, GAVE_UP), "queued again": ("queued", 1, None),
            "claimed again": ("running", 2, None)}[newer]
    assert (run.status, run.attempts, run.error) == want
    assert run.storage_key is None and run.attachment_id is None
    assert await db.scalar(select(Attachment)) is None
    assert await list_keys(f"reports/{ini_id}/{run_id}") == []       # what it made is gone too
    kinds = (await db.scalars(select(Notification.kind))).all()
    assert kinds == (["report_failed"] if newer == "given up on" else [])
    assert any(str(run_id) in r.getMessage() and "taken over" in r.getMessage()
               for r in caplog.records)


async def _taken_over(db, run_id) -> None:
    """While a worker is on the run, another copy puts it back in the queue."""
    (await _row(db, run_id)).started_at = (
        datetime.now(UTC) - timedelta(minutes=STALE_MINUTES + 1))
    await db.commit()
    assert (await recover_stale(db)).requeued == [run_id]


async def test_a_late_result_leaves_the_newer_file(db, monkeypatch):
    """The other copy has claimed the run again and completed it by the time
    the first try is done: its row, its file and its attachment stand."""
    class TwoTries(FakeModule):
        async def build(self, db_, run, *, renderer=None):
            if run.attempts == 2:
                return ReportResult(content=b"%PDF the newer", filename="new.pdf")
            await _taken_over(db, run.id)
            assert await worker.run_once(get_sessionmaker()) is True        # the other copy
            return ReportResult(content=b"%PDF the older one", filename="old.pdf")

    monkeypatch.setattr(worker, "get_module", lambda t: TwoTries())
    run_id, _, ini_id = await _run(db, notify=True)
    assert await worker.run_once(get_sessionmaker()) is True
    run = await _row(db, run_id)
    newer = (f"reports/{ini_id}/{run_id}-2.pdf", "new.pdf", len(b"%PDF the newer"))
    assert (run.status, run.attempts) == ("completed", 2)
    assert (run.storage_key, run.filename, run.size_bytes) == newer
    [att] = (await db.scalars(select(Attachment))).all()
    assert (att.storage_key, att.filename, att.size_bytes) == newer
    assert await get_object(run.storage_key) == b"%PDF the newer"
    assert await list_keys(f"reports/{ini_id}/{run_id}") == [run.storage_key]
    assert (await db.scalars(select(Notification.kind))).all() == ["report_ready"]


async def test_a_dropped_file_that_cannot_be_deleted_changes_nothing(db, monkeypatch, caplog):
    async def refused(key):
        raise OSError("https://storage.internal refused")

    monkeypatch.setattr(worker, "delete_object", refused, raising=False)
    monkeypatch.setattr(worker, "get_module",
                        lambda t: LateModule(lambda run_id: _taken_over(db, run_id)))
    run_id, _, ini_id = await _run(db, notify=True)
    with caplog.at_level(logging.INFO, logger="serversherpa.reports.worker"):
        assert await worker.run_once(get_sessionmaker()) is True
    run = await _row(db, run_id)
    assert (run.status, run.attempts, run.storage_key) == ("queued", 1, None)
    assert await db.scalar(select(Notification)) is None
    [line] = [r.getMessage() for r in caplog.records if "could not delete" in r.getMessage()]
    assert f"reports/{ini_id}/{run_id}-1.pdf" in line and "OSError" in line
    assert "storage.internal" not in caplog.text                 # the class, never the text
    assert f"run {run_id} finished status=taken over" in caplog.messages


@pytest.mark.parametrize("why", ["an attachment points at it", "nobody can say"])
async def test_a_dropped_file_that_may_be_in_use_is_kept(db, monkeypatch, why):
    run_id, person_id, ini_id = await _run(db)
    key = f"reports/{ini_id}/{run_id}-1.pdf"
    maker, sessions = get_sessionmaker(), []

    def failing_third():
        """The build's session, the one that ends the run, and then the check."""
        sessions.append(1)
        if why == "nobody can say" and len(sessions) == 3:
            raise ConnectionError("database gone")
        return maker()

    async def meanwhile(_run_id):
        await _taken_over(db, run_id)
        if why == "an attachment points at it":
            db.add(Attachment(entity_type="initiative", entity_id=ini_id, kind="document",
                              storage_key=key, filename="x.pdf", content_type="application/pdf",
                              size_bytes=1, uploaded_by=person_id))
            await db.commit()

    monkeypatch.setattr(worker, "get_module", lambda t: LateModule(meanwhile))
    assert await worker.run_once(failing_third) is True
    assert len(sessions) == 3
    assert (await _row(db, run_id)).status == "queued"
    assert await get_object(key) == b"%PDF-1.4 fake"


@pytest.fixture
def lost_reply(monkeypatch):
    """The commit that completes a run goes through, and then raises."""
    commit = AsyncSession.commit

    async def commit_and_raise(self):
        completing = any(isinstance(row, ReportRun) and row.status == "completed"
                         for row in self.dirty)
        await commit(self)
        if completing:
            raise ConnectionError("the reply was lost")

    monkeypatch.setattr(AsyncSession, "commit", commit_and_raise)


async def test_a_run_completed_by_a_commit_whose_reply_was_lost(
        db, monkeypatch, caplog, lost_reply):
    monkeypatch.setattr(worker, "get_module", lambda t: FakeModule())
    run_id, _, ini_id = await _run(db, notify=True)
    with caplog.at_level(logging.INFO, logger="serversherpa.reports.worker"):
        assert await worker.run_once(get_sessionmaker()) is True
    run = await _row(db, run_id)
    assert (run.status, run.error) == ("completed", None)
    assert run.storage_key == f"reports/{ini_id}/{run_id}-1.pdf"
    assert await get_object(run.storage_key) == b"%PDF-1.4 fake"
    assert (await db.scalars(select(Attachment.id))).all() == [run.attachment_id]
    assert (await db.scalars(select(Notification.kind))).all() == ["report_ready"]
    assert f"run {run_id} finished status=completed" in caplog.messages
    assert "taken over" not in caplog.text


@pytest.mark.parametrize("state", ["taken over", "completed", "failed"])
async def test_a_crash_in_the_worker_logs_how_the_run_really_ended(db, monkeypatch, caplog, state):
    """The last resort: process_run itself raised, before or after the run
    was somebody else's or over."""
    process_run = worker.process_run

    async def crash(session, run, **kwargs):
        if state == "taken over":
            await _taken_over(db, run.id)
        elif state == "completed":
            await process_run(session, run, **kwargs)
        raise RuntimeError("database gone")

    monkeypatch.setattr(worker, "get_module", lambda t: FakeModule())
    monkeypatch.setattr(worker, "process_run", crash)
    run_id, *_ = await _run(db)
    with caplog.at_level(logging.INFO, logger="serversherpa.reports.worker"):
        assert await worker.run_once(get_sessionmaker()) is True
    assert f"run {run_id} finished status={state}" in caplog.messages
    assert ("taken over by another copy" in caplog.text) is (state == "taken over")
    run = await _row(db, run_id)
    assert (run.status, run.error) == {
        "taken over": ("queued", None), "completed": ("completed", None),
        "failed": ("failed", "worker_error: database gone")}[state]


async def test_the_traceback_of_a_failed_render_is_in_the_log(db, monkeypatch, caplog):
    """The run's error stays short; the log is where a developer looks."""
    from serversherpa.reports import learning_compliance

    monkeypatch.setattr(learning_compliance, "render_html", lambda *args, **kwargs: None)
    run_id, *_ = await _run(db, report_type="learning_compliance",
                            definition_name="Learning compliance", options={"format": "pdf"},
                            with_initiative=False)
    with caplog.at_level(logging.ERROR, logger="serversherpa.reports.worker"):
        assert await worker.run_once(get_sessionmaker()) is True
    run = await _row(db, run_id)
    assert run.status == "failed" and run.error.startswith("RenderFailed: ")
    assert "\n" not in run.error and "Traceback" not in run.error
    [record] = [r for r in caplog.records if str(run_id) in r.getMessage()]
    logged = logging.Formatter().format(record)
    assert "in _print_html" in logged and "weasyprint" in logged       # where it went wrong


async def test_a_long_traceback_is_cut_to_its_last_part(db, monkeypatch, caplog):
    """A page nested a few hundred deep fails that many calls down in WeasyPrint: half a million
    characters."""
    from serversherpa.reports.child_pdf import RenderFailed
    deep = RenderFailed("RecursionError: too deep")
    deep.add_note("In the child process:\n" + "".join(
        f'  File "blocks.py", line {n}, in layout\n' for n in range(20_000))
        + "RecursionError: too deep")
    monkeypatch.setattr(worker, "get_module", lambda t: FakeModule(fail=deep))
    run_id, *_ = await _run(db)
    with caplog.at_level(logging.ERROR, logger="serversherpa.reports.worker"):
        assert await worker.run_once(get_sessionmaker()) is True
    assert (await _row(db, run_id)).error == "RenderFailed: RecursionError: too deep"
    [record] = [r for r in caplog.records if str(run_id) in r.getMessage()]
    first, cut, *rest = logging.Formatter().format(record).splitlines()
    assert first == f"run {run_id} failed: RecursionError: too deep"
    assert re.fullmatch(r"\[the first [\d,]+ characters of the traceback are cut\]", cut)
    assert worker.TRACEBACK_MAX - 100 < len("\n".join(rest)) <= worker.TRACEBACK_MAX
    # whole lines, and what went wrong comes last
    assert rest[0].startswith('  File "blocks.py", line ')
    assert rest[-2:] == ['  File "blocks.py", line 19999, in layout', "RecursionError: too deep"]


async def test_a_child_that_dies_fails_the_run_and_the_worker_goes_on(db, monkeypatch):
    from serversherpa.reports.child_pdf import RenderFailed
    died = RenderFailed("the PDF renderer stopped (exit code -9)")
    monkeypatch.setattr(worker, "get_module", lambda t: FakeModule(fail=died))
    run_id, person_id, _ = await _run(db, notify=True)
    assert await worker.run_once(get_sessionmaker()) is True
    run = await _row(db, run_id)
    assert (run.status, run.error) == (
        "failed", "RenderFailed: the PDF renderer stopped (exit code -9)")
    n = await db.scalar(select(Notification).where(Notification.person_id == person_id))
    assert n.kind == "report_failed" and n.body == run.error
    monkeypatch.setattr(worker, "get_module", lambda t: FakeModule())
    after, *_ = await _run(db)
    assert await worker.run_once(get_sessionmaker()) is True
    assert (await _row(db, after)).status == "completed"


async def test_run_once_completes_uploads_attaches_and_notifies(db, monkeypatch):
    monkeypatch.setattr(worker, "get_module", lambda t: FakeModule())
    run_id, person_id, ini_id = await _run(db, notify=True)
    assert await worker.run_once(get_sessionmaker()) is True
    run = await db.get(ReportRun, run_id)
    assert run.status == "completed" and run.finished_at is not None
    assert run.storage_key == f"reports/{ini_id}/{run_id}-1.pdf"
    assert run.filename.startswith("Move Report - NAP11") and run.size_bytes == len(b"%PDF-1.4 fake")
    assert await get_object(run.storage_key) == b"%PDF-1.4 fake"
    att = await db.get(Attachment, run.attachment_id)
    assert (att.entity_type, str(att.entity_id), att.kind, att.content_type,
            att.uploaded_by, att.filename) == (
        "initiative", str(ini_id), "document", "application/pdf", person_id, run.filename)
    assert att.visibility == "internal", "report files start staff-only"
    log = await db.scalar(select(AuditLog).where(AuditLog.entity_type == "initiative",
                                                 AuditLog.action == "attachment.add"))
    assert log is not None, "the worker's attachment is audited like a manual upload"
    assert (log.actor_person_id, log.entity_id) == (person_id, str(ini_id))
    assert log.changes == {"filename": {"from": None, "to": run.filename}}
    n = await db.scalar(select(Notification).where(Notification.person_id == person_id))
    assert n.kind == "report_ready" and n.title == "Move Report is ready" and n.body == "NAP11"
    assert n.link == f"/reports?tab=history&run={run_id}" and n.payload == {"run_id": str(run_id)}


async def test_run_once_without_notify_writes_no_inbox_row(db, monkeypatch):
    monkeypatch.setattr(worker, "get_module", lambda t: FakeModule())
    await _run(db, notify=False)
    await worker.run_once(get_sessionmaker())
    assert await db.scalar(select(Notification)) is None


async def test_build_failure_marks_failed_and_notifies(db, monkeypatch):
    from serversherpa.reports.rack_renderer import RackRendererUnavailable
    monkeypatch.setattr(worker, "get_module",
                        lambda t: FakeModule(fail=RackRendererUnavailable("renderer script not found: x")))
    run_id, person_id, _ = await _run(db, notify=True)
    await worker.run_once(get_sessionmaker())
    run = await db.get(ReportRun, run_id)
    assert run.status == "failed" and run.attachment_id is None
    assert run.error.startswith("rack renderer unavailable: renderer script not found")
    n = await db.scalar(select(Notification).where(Notification.person_id == person_id))
    assert n.kind == "report_failed" and n.body == run.error


async def test_initiative_unavailable_and_timeout(db, monkeypatch):
    from serversherpa.reports.move_report.gather import InitiativeUnavailable
    monkeypatch.setattr(worker, "get_module", lambda t: FakeModule(fail=InitiativeUnavailable("x")))
    run_id, *_ = await _run(db)
    await worker.run_once(get_sessionmaker())
    assert (await db.get(ReportRun, run_id)).error == "initiative_unavailable"
    monkeypatch.setattr(worker, "get_module", lambda t: FakeModule(slow=1.0))
    monkeypatch.setattr(worker, "RUN_TIMEOUT_SECONDS", 0.1)
    run_id, *_ = await _run(db)
    await worker.run_once(get_sessionmaker())
    run = await db.get(ReportRun, run_id)
    assert run.status == "failed" and "timed out" in run.error
    # the cancelled build must not leave the run half-finished or still claimed
    assert run.finished_at is not None
    assert await worker.run_once(get_sessionmaker()) is False    # queue empty


async def test_notify_failure_does_not_flip_a_completed_run(db, monkeypatch, caplog):
    """An inbox write is best-effort: it happens in its own session after the
    terminal state is committed, so it can never undo a finished report."""
    monkeypatch.setattr(worker, "get_module", lambda t: FakeModule())

    async def boom(*args, **kwargs):
        raise RuntimeError("inbox down")

    monkeypatch.setattr(worker, "notify", boom)
    run_id, person_id, ini_id = await _run(db, notify=True)
    with caplog.at_level(logging.WARNING, logger="serversherpa.reports.worker"):
        assert await worker.run_once(get_sessionmaker()) is True
    run = await db.get(ReportRun, run_id)
    assert run.status == "completed" and run.error is None
    assert run.storage_key == f"reports/{ini_id}/{run_id}-1.pdf"
    assert run.attachment_id is not None
    assert await db.get(Attachment, run.attachment_id) is not None
    assert await db.scalar(select(Notification)) is None
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any(str(run_id) in m for m in warnings), warnings


async def test_db_error_during_build_reports_the_real_error(db, monkeypatch):
    """A build that poisons its own transaction must still report ITS error —
    not the PendingRollbackError of a session reused after the fact."""
    monkeypatch.setattr(worker, "get_module", lambda t: DbErrorModule())
    run_id, person_id, _ = await _run(db, notify=True)
    assert await worker.run_once(get_sessionmaker()) is True
    run = await db.get(ReportRun, run_id)
    assert run.status == "failed" and run.attachment_id is None
    assert run.error.startswith("ProgrammingError:"), run.error
    assert "rolled back" not in run.error
    n = await db.scalar(select(Notification).where(Notification.person_id == person_id))
    assert n is not None and n.kind == "report_failed" and n.body == run.error


XLSX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class StubXlsxModule:
    """A minimal non-PDF report module — stands in for
    reports/site_move_survey (built in a later task) so the worker's
    non-PDF path can be exercised without it."""
    report_type = "stub_site_move_survey"

    def default_options(self):
        return {}

    def validate_options(self, o):
        return o

    async def build(self, db, run, *, renderer=None):
        return ReportResult(content=b"PK\x03\x04 fake xlsx bytes",
                            filename="Site & Move Survey - Acme - 2026-09-11 1200.xlsx",
                            content_type=XLSX_CONTENT_TYPE)


async def test_worker_stores_a_non_pdf_result_with_its_content_type(db, monkeypatch):
    """The registry, not the worker, decides content type and extension —
    monkeypatching registry() (rather than worker.get_module directly)
    proves the worker really goes through the module lookup the report
    framework exposes, the same path a real site_move_survey module
    would register through."""
    from serversherpa.reports import registry as registry_module

    stub = StubXlsxModule()
    monkeypatch.setattr(registry_module, "registry", lambda: {stub.report_type: stub})

    run_id, person_id, ini_id = await _run(
        db, notify=False, report_type=stub.report_type, definition_name="Stub Survey",
        options={})
    assert await worker.run_once(get_sessionmaker()) is True
    run = await db.get(ReportRun, run_id)
    assert run.status == "completed" and run.finished_at is not None
    assert run.storage_key == f"reports/{ini_id}/{run_id}-1.xlsx"
    assert run.filename == "Site & Move Survey - Acme - 2026-09-11 1200.xlsx"
    assert run.size_bytes == len(b"PK\x03\x04 fake xlsx bytes")
    assert await get_object(run.storage_key) == b"PK\x03\x04 fake xlsx bytes"
    att = await db.get(Attachment, run.attachment_id)
    assert att.content_type == XLSX_CONTENT_TYPE
    assert att.filename == run.filename


async def test_worker_run_with_no_initiative_stores_but_attaches_nothing(db, monkeypatch):
    """A Site & Move Survey run for a partner + manually chosen sites has no
    initiative to attach to — the worker must still store the file and
    complete the run, just skip the Attachment/audit row."""
    from serversherpa.reports import registry as registry_module

    stub = StubXlsxModule()
    monkeypatch.setattr(registry_module, "registry", lambda: {stub.report_type: stub})

    run_id, person_id, ini_id = await _run(
        db, notify=True, report_type=stub.report_type, definition_name="Stub Survey",
        options={}, with_initiative=False)
    assert ini_id is None
    assert await worker.run_once(get_sessionmaker()) is True
    run = await db.get(ReportRun, run_id)
    assert run.status == "completed" and run.attachment_id is None
    assert run.storage_key == f"reports/standalone/{run_id}-1.xlsx"
    assert await get_object(run.storage_key) == b"PK\x03\x04 fake xlsx bytes"
    assert await db.scalar(select(AuditLog).where(
        AuditLog.entity_type == "initiative", AuditLog.action == "attachment.add")) is None
    # the requester still gets their inbox notification even with no initiative
    n = await db.scalar(select(Notification).where(Notification.person_id == person_id))
    assert n is not None and n.kind == "report_ready" and n.body == "—"


async def test_run_forever_sweeps_stale_runs_periodically(db, monkeypatch):
    monkeypatch.setattr("serversherpa.system.db_logging.install", lambda name: None)
    monkeypatch.setattr(worker, "STALE_SWEEP_SECONDS", 0.05)

    async def no_claim(session):
        return None

    monkeypatch.setattr(worker, "claim_next", no_claim)
    task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
    try:
        await asyncio.sleep(0.1)
        # queued AFTER the startup sweep — only a periodic sweep can catch it
        run_id, *_ = await _run(db, status="running",
                                started_at=datetime.now(UTC)
                                - timedelta(minutes=STALE_MINUTES + 1))
        for _ in range(60):
            await asyncio.sleep(0.05)
            row = await db.scalar(
                select(ReportRun).where(ReportRun.id == run_id)
                .execution_options(populate_existing=True))
            if row.status == "queued":
                break
        assert row.status == "queued" and row.started_at is None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_run_forever_idles_while_paused_then_resumes(db, monkeypatch):
    from serversherpa.system import registry

    monkeypatch.setattr("serversherpa.system.db_logging.install", lambda name: None)
    monkeypatch.setattr(registry, "start_heartbeat",                 # 5 s is too slow here
                        lambda name, kind, meta_fn=None: asyncio.create_task(
                            registry.heartbeat_loop(name, kind, interval=0.05,
                                                    meta_fn=meta_fn)))
    paused = {"on": True}

    async def fake_paused(sessionmaker):
        return paused["on"]

    monkeypatch.setattr("serversherpa.system.admin_config.workers_paused", fake_paused)
    calls = {"n": 0}

    async def counting_claim(session):
        calls["n"] += 1
        return None

    monkeypatch.setattr(worker, "claim_next", counting_claim)
    task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
    try:
        row = None
        for _ in range(60):
            await asyncio.sleep(0.05)
            row = await db.scalar(
                select(SystemProcess).where(SystemProcess.name == "report-worker")
                .execution_options(populate_existing=True))
            if row is not None and row.meta == {"paused": True}:
                break
        assert row is not None and row.meta == {"paused": True}
        assert calls["n"] == 0                          # nothing claimed while paused
        paused["on"] = False
        for _ in range(60):
            await asyncio.sleep(0.05)
            if calls["n"]:
                break
        assert calls["n"] > 0                           # claims resume
        assert not task.done()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_run_forever_heartbeats_idles_when_paused_and_survives_claim_blip(db, monkeypatch, caplog):
    monkeypatch.setattr("serversherpa.system.db_logging.install", lambda name: None)
    calls = {"n": 0}

    async def flaky_claim(session):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("db blip")
        return None

    monkeypatch.setattr(worker, "claim_next", flaky_claim)
    task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
    try:
        for _ in range(80):
            await asyncio.sleep(0.05)
            row = await db.scalar(select(SystemProcess).where(SystemProcess.name == "report-worker"))
            if row is not None and calls["n"] >= 3:
                break
        assert row is not None and row.kind == "worker"
        assert not task.done()                          # the blip did not kill the loop
        assert calls["n"] >= 3
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


# ── Move Scan History: real module, xlsx and pdf content types ──────

async def _seed_scan_history_roster(db, ini_id, legacy_id):
    asset = Asset(legacy_id=legacy_id, serial_number=f"SN-{legacy_id}", name="Widget")
    db.add(asset)
    await db.flush()
    db.add(InitiativeAsset(initiative_id=ini_id, asset_id=asset.id))
    db.add(ProcessedScan(
        scanned_value=f"EPC-{legacy_id}", scan_type="rfid", scanned_at=datetime.now(UTC),
        processed_at=datetime.now(UTC), match_type="asset", asset_id=asset.id, status="complete"))
    await db.commit()


async def test_worker_stores_move_scan_history_xlsx_with_its_content_type(db):
    """No monkeypatch of get_module here — this goes through the real
    move_scan_history module via the registry, proving the worker's
    generic build/upload path works for it end to end."""
    run_id, person_id, ini_id = await _run(
        db, notify=False, report_type="move_scan_history", definition_name="Move Scan History",
        options={"format": "xlsx", "status_columns": "pipeline"})
    await _seed_scan_history_roster(db, ini_id, 7001)

    assert await worker.run_once(get_sessionmaker()) is True
    run = await db.get(ReportRun, run_id)
    assert run.status == "completed", run.error
    assert run.storage_key == f"reports/{ini_id}/{run_id}-1.xlsx"
    assert run.filename.endswith(".xlsx")
    stored = await get_object(run.storage_key)
    assert stored[:2] == b"PK"                           # xlsx zip magic
    att = await db.get(Attachment, run.attachment_id)
    assert att.content_type == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


async def test_worker_stores_move_scan_history_pdf_with_its_content_type(db):
    run_id, person_id, ini_id = await _run(
        db, notify=False, report_type="move_scan_history", definition_name="Move Scan History",
        options={"format": "pdf", "status_columns": "pipeline"})
    await _seed_scan_history_roster(db, ini_id, 7002)

    assert await worker.run_once(get_sessionmaker()) is True
    run = await db.get(ReportRun, run_id)
    assert run.status == "completed", run.error
    assert run.storage_key == f"reports/{ini_id}/{run_id}-1.pdf"
    assert run.filename.endswith(".pdf")
    stored = await get_object(run.storage_key)
    assert stored[:4] == b"%PDF"
    att = await db.get(Attachment, run.attachment_id)
    assert att.content_type == "application/pdf"


# ── the PDFs WeasyPrint prints: in a child process, never here ───────

@pytest.mark.parametrize(("report_type", "options"), [
    ("move_report", ALL_ON),
    ("move_scan_history", {"format": "pdf", "status_columns": "pipeline"}),
    ("timesheet", {"from": "2026-10-01", "to": "2026-10-31", "format": "pdf"}),
    ("learning_compliance", {"format": "pdf"}),
])
async def test_worker_pdf_reports_render_in_a_child(db, monkeypatch, report_type, options):
    """The real modules, start to finish. WeasyPrint is broken in this
    process, so a PDF can only have come from another one."""
    import weasyprint

    from serversherpa.reports.move_report import render

    def here(*args, **kwargs):
        raise AssertionError("rendered in the worker's own process")

    for owner, name in ((render, "render_pdf_async"), (render, "_pdf"), (weasyprint, "HTML")):
        monkeypatch.setattr(owner, name, here)
    run_id, *_ = await _run(db, report_type=report_type, definition_name=report_type,
                            options=options)
    assert await worker.run_once(get_sessionmaker()) is True
    run = await _row(db, run_id)
    assert run.status == "completed", run.error
    assert run.filename.endswith(".pdf")
    assert (await get_object(run.storage_key)).startswith(b"%PDF")


async def _child() -> multiprocessing.Process:
    """The process a render runs in, once it is there."""
    async with asyncio.timeout(HANG_SECONDS):
        while not (children := multiprocessing.active_children()):
            await asyncio.sleep(0.01)
    [child] = children
    return child


async def test_a_run_past_its_time_stops_its_render(db, monkeypatch):
    """The timeout ends the work, not only the wait for it."""
    from serversherpa.reports import learning_compliance

    monkeypatch.setattr(learning_compliance, "render_html",
                        lambda *args, **kwargs: "<p>x</p>" * 200_000)      # minutes to print
    run_id, *_ = await _run(db, report_type="learning_compliance",
                            definition_name="Learning compliance", options={"format": "pdf"},
                            with_initiative=False)
    running = asyncio.create_task(worker.run_once(get_sessionmaker()))
    child = await _child()
    time_passes(monkeypatch, worker.RUN_TIMEOUT_SECONDS + 1)
    assert await asyncio.wait_for(running, HANG_SECONDS) is True
    run = await _row(db, run_id)
    assert (run.status, run.error) == ("failed", "timed out after 300s")
    assert _gone(child.pid)
