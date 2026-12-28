"""Worker loop: claim -> process -> terminal status, against real MinIO.
Also what happens to a job whose worker stopped: the beat that keeps a live
job from looking abandoned, and the sweep that restarts or gives up on the
others."""

import asyncio
import logging
import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, update

from serversherpa.db.engine import get_sessionmaker
from serversherpa.db.models import (
    Asset,
    ImportJob,
    Initiative,
    InitiativeAsset,
    Notification,
    Person,
)
from serversherpa.imports import jobs, move_assets, worker
from serversherpa.imports.jobs import claim_next
from serversherpa.imports.worker import run_once
from serversherpa.services.storage import get_object, put_object

CSV = b"Serial Number,Asset Name\nSN-W1,web-01\nSN-W2,web-02\n"


async def _job(db, *, phase="validate", content=CSV, filename="ft.csv",
               status="queued", options=None):
    ini = Initiative(name=f"Move {uuid.uuid4().hex[:6]}",
                     initiative_type="move", status="planned")
    db.add(ini)
    await db.flush()
    job = ImportJob(kind="move_assets", initiative_id=ini.id,
                    filename=filename, phase=phase, status=status,
                    options=options or {})
    db.add(job)
    await db.flush()
    key = f"import-jobs/{ini.id}/{job.id}/{filename}"
    await put_object(key, content, "text/csv")
    job.file_key = key
    await db.commit()
    return job.id, ini.id


async def test_storage_get_object_roundtrip(db):
    await put_object("import-jobs/test/roundtrip.bin", b"hello", "text/plain")
    assert await get_object("import-jobs/test/roundtrip.bin") == b"hello"


async def test_claim_next_marks_running_oldest_first(db):
    job1, _ = await _job(db)
    job2, _ = await _job(db)
    claimed = await claim_next(db)
    assert claimed.id == job1
    assert claimed.status == "running"
    assert claimed.started_at is not None and claimed.progress_at is not None
    claimed2 = await claim_next(db)
    assert claimed2.id == job2
    assert await claim_next(db) is None


async def test_run_once_validate_job(db):
    job_id, _ = await _job(db)
    assert await run_once(get_sessionmaker()) is True
    job = await db.get(ImportJob, job_id)
    assert job.status == "completed"
    assert job.phase == "validate"
    assert job.total_rows == 2
    assert job.results["summary"]["created"] == 2
    assert len(job.results["details"]) == 2
    # validate never writes
    assert await db.scalar(select(func.count()).select_from(Asset)) == 0


async def test_run_once_commit_job_writes(db):
    job_id, ini_id = await _job(db, phase="commit")
    assert await run_once(get_sessionmaker()) is True
    job = await db.get(ImportJob, job_id)
    assert job.status == "completed"
    assert (job.created_count, job.updated_count) == (2, 0)
    assert await db.scalar(select(func.count()).select_from(Asset)) == 2
    assert await db.scalar(select(func.count()).where(
        InitiativeAsset.initiative_id == ini_id)
        .select_from(InitiativeAsset)) == 2


async def test_an_updated_list_records_its_job_and_counts_what_it_changed(db):
    """SN-W1 gets a rack, SN-W2 stays as it was."""
    _, ini_id = await _job(db, phase="commit")
    assert await run_once(get_sessionmaker()) is True
    job_id, _ = await _job(db, phase="commit", content=(
        b"Serial Number,Destination Rack\nSN-W1,B2\nSN-W2,\n"))
    await _set(job_id, initiative_id=ini_id)
    assert await run_once(get_sessionmaker()) is True

    job = await _fresh(job_id)
    assert (job.created_count, job.updated_count) == (0, 1)
    assert job.results["summary"]["unchanged"] == 1
    async with get_sessionmaker()() as s:
        records = dict((await s.execute(
            select(Asset.serial_number, InitiativeAsset.ft_changes)
            .join(InitiativeAsset, InitiativeAsset.asset_id == Asset.id))).all())
    assert records == {"sn-w2": None, "sn-w1": {
        "job_id": str(job_id), "status": "loaded_in_system",
        "fields": {"destination_rack": {"from": None, "to": "B2"}}}}


async def test_run_once_bad_file_fails_job(db):
    job_id, _ = await _job(db, content=b"Asset Name\nx\n")  # no serial column
    await run_once(get_sessionmaker())
    job = await db.get(ImportJob, job_id)
    assert job.status == "failed"
    assert job.error == "missing_serial_column"
    assert job.finished_at is not None


async def test_run_once_respects_pre_cancel(db):
    job_id, _ = await _job(db)
    job = await db.get(ImportJob, job_id)
    job.cancel_requested = True
    await db.commit()
    await run_once(get_sessionmaker())
    await db.refresh(job)
    assert job.status == "cancelled"


async def test_run_once_empty_queue(db):
    assert await run_once(get_sessionmaker()) is False


# ── interrupted jobs ────────────────────────────────────────────────

async def _set(job_id, **values) -> None:
    """Change a job row the way another process would (committed)."""
    async with get_sessionmaker()() as s:
        await s.execute(update(ImportJob).where(ImportJob.id == job_id).values(**values))
        await s.commit()


async def _fresh(job_id) -> ImportJob:
    async with get_sessionmaker()() as s:
        return await s.get(ImportJob, job_id)


async def _claim() -> uuid.UUID | None:
    """The id of the job a worker would claim now, in a session of its own."""
    async with get_sessionmaker()() as s:
        job = await claim_next(s)
        return job.id if job else None


async def _until(check, *, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if await check():
            return True
        await asyncio.sleep(0.02)
    return False


def _ago(**kw) -> datetime:
    return datetime.now(UTC) - timedelta(**kw)


def _ids(given_up) -> list[uuid.UUID]:
    return [job.id for job in given_up]


async def _run_and_kill_after_first_batch(monkeypatch) -> None:
    """Run the queued job and stop the worker the way a restart does, right
    after the first batch is committed: nothing marks the job as ended."""
    real = worker.run_import

    async def killed(*args, **kwargs):
        async def die() -> bool:
            raise asyncio.CancelledError
        return await real(*args, **{**kwargs, "is_cancelled": die})

    with monkeypatch.context() as m:
        m.setattr(worker, "run_import", killed)
        with pytest.raises(asyncio.CancelledError):
            await run_once(get_sessionmaker())


async def test_recover_stale_requeues_only_a_silent_job(db):
    silent, _ = await _job(db, status="running")
    alive, _ = await _job(db, status="running")
    await _set(silent, progress_at=_ago(minutes=11), started_at=_ago(minutes=20))
    await _set(alive, progress_at=_ago(minutes=9))
    recovered = await jobs.recover_stale(db)
    assert (recovered.requeued, recovered.failed) == ([silent], [])
    job = await _fresh(silent)
    assert (job.status, job.started_at) == ("queued", None)
    assert (await _fresh(alive)).status == "running"
    again = await jobs.recover_stale(db)
    assert (again.requeued, again.failed) == ([], [])


async def test_stale_job_is_requeued_while_the_worker_runs(db, monkeypatch):
    """The start-up sweep is long past when this job's worker dies, so only a
    sweep in the loop can find it."""
    monkeypatch.setattr("serversherpa.system.db_logging.install", lambda name: None)
    monkeypatch.setattr(worker, "RECOVER_SECONDS", 0.1, raising=False)
    first, _ = await _job(db)
    task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
    try:
        async def first_done() -> bool:
            return (await _fresh(first)).status == "completed"

        assert await _until(first_done)                # start-up is over
        stuck, _ = await _job(db, status="running")
        await _set(stuck, progress_at=_ago(minutes=11))

        async def stuck_done() -> bool:
            return (await _fresh(stuck)).status == "completed"

        assert await _until(stuck_done)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_job_stuck_for_hours_is_failed_not_rerun(db):
    job_id, ini_id = await _job(db, phase="commit")
    assert await run_once(get_sessionmaker()) is True
    # the assets moved on after the import; its job row still says "running"
    await db.execute(update(InitiativeAsset).where(InitiativeAsset.initiative_id == ini_id)
                     .values(status="racked"))
    await db.commit()
    await _set(job_id, status="running", progress_at=_ago(hours=3), finished_at=None)

    recovered = await jobs.recover_stale(db)

    assert (recovered.requeued, _ids(recovered.failed)) == ([], [job_id])
    job = await _fresh(job_id)
    assert (job.status, job.error) == ("failed", "interrupted")
    assert job.finished_at is not None
    assert await run_once(get_sessionmaker()) is False         # nothing left to claim
    async with get_sessionmaker()() as s:
        assert set(await s.scalars(select(InitiativeAsset.status).where(
            InitiativeAsset.initiative_id == ini_id))) == {"racked"}


@pytest.mark.parametrize("kind", ["move_assets", "asset_bulk_update", "move_setup"])
async def test_job_that_keeps_stopping_is_failed_after_three_requeues(db, kind):
    """A job that takes its worker down every time is claimed again each
    time, so it is never silent for hours: the count is what ends it."""
    me = Person(first_name="Ada", last_name="Owner")
    db.add(me)
    await db.flush()
    job = ImportJob(kind=kind, filename="a.csv", phase="commit", status="queued",
                    created_by=me.id, options={"approve_all": True}, payload=[{"row": 2}])
    db.add(job)
    await db.commit()
    first_start = None
    for n in (1, 2, 3):
        assert await _claim() == job.id
        first_start = first_start or (await _fresh(job.id)).started_at.isoformat()
        await _set(job.id, progress_at=_ago(minutes=11))
        await worker._recover(get_sessionmaker(), {"failed": False})
        row = await _fresh(job.id)
        assert (row.status, row.options) == ("queued", {
            "approve_all": True, "requeues": n, "first_started_at": first_start})
    assert await db.scalar(select(func.count()).select_from(Notification)) == 0

    assert await _claim() == job.id
    await _set(job.id, progress_at=_ago(minutes=11))
    await worker._recover(get_sessionmaker(), {"failed": False})

    row = await _fresh(job.id)
    assert (row.status, row.error, row.payload) == {
        "move_assets": ("failed", "interrupted", [{"row": 2}]),
        "asset_bulk_update": ("failed", "interrupted", None),
        "move_setup": ("failed", "worker_error", [{"row": 2}]),
    }[kind]
    assert await _claim() is None
    assert [n.kind for n in await db.scalars(select(Notification))] == ["bulk_action_failed"]


async def test_recover_stale_measures_from_the_given_time(db):
    job_id, _ = await _job(db, status="running")
    await _set(job_id, progress_at=datetime.now(UTC))
    later = datetime.now(UTC) + timedelta(hours=jobs.GIVE_UP_HOURS, minutes=1)
    assert (await jobs.recover_stale(db)).requeued == []
    assert _ids((await jobs.recover_stale(db, now=later)).failed) == [job_id]


async def test_a_given_up_bulk_update_drops_its_payload(db):
    job = ImportJob(kind="asset_bulk_update", filename="a.csv", phase="commit",
                    status="running", payload=[{"row": 2, "cells": {}}],
                    progress_at=_ago(hours=3))
    db.add(job)
    await db.commit()
    assert _ids((await jobs.recover_stale(db)).failed) == [job.id]
    row = await _fresh(job.id)
    assert (row.status, row.error, row.payload) == ("failed", "interrupted", None)


async def test_given_up_job_tells_its_owner(db):
    me = Person(first_name="Ada", last_name="Owner")
    db.add(me)
    await db.commit()
    job_id, ini_id = await _job(db, phase="commit", status="running")
    await _set(job_id, created_by=me.id, progress_at=_ago(hours=3))
    check_id, _ = await _job(db, status="running")             # a check says nothing
    await _set(check_id, created_by=me.id, progress_at=_ago(hours=3))

    await worker._recover(get_sessionmaker(), {"failed": False})

    assert (await _fresh(job_id)).status == (await _fresh(check_id)).status == "failed"
    [notice] = await db.scalars(select(Notification))
    assert (notice.person_id, notice.kind, notice.title, notice.link) == (
        me.id, "bulk_action_failed", "From-To import failed",
        f"/initiatives/{ini_id}/import-assets")
    # the next sweep has nothing to give up on, so nobody is told twice
    await worker._recover(get_sessionmaker(), {"failed": False})
    assert await db.scalar(select(func.count()).select_from(Notification)) == 1


async def test_a_job_that_waited_too_long_after_a_stop_is_failed_when_claimed(db):
    """Put back in the queue in time, but then no worker ran for hours: the first run's rows
    have moved on by now, as they would for a job that was silent that long."""
    me = Person(first_name="Ada", last_name="Owner")
    db.add(me)
    await db.commit()
    job_id, ini_id = await _job(db, phase="commit")
    assert await run_once(get_sessionmaker()) is True
    async with get_sessionmaker()() as s:
        await s.execute(update(InitiativeAsset).where(InitiativeAsset.initiative_id == ini_id)
                        .values(status="racked"))
        await s.commit()
    # its worker stopped at the end, before the job could say it was done
    await _set(job_id, status="running", finished_at=None, created_by=me.id,
               started_at=_ago(hours=2, minutes=1), progress_at=_ago(minutes=11))
    assert (await jobs.recover_stale(db)).requeued == [job_id]

    assert await run_once(get_sessionmaker()) is True

    job = await _fresh(job_id)
    assert (job.status, job.error) == ("failed", "interrupted")
    assert job.finished_at is not None
    async with get_sessionmaker()() as s:
        assert set(await s.scalars(select(InitiativeAsset.status).where(
            InitiativeAsset.initiative_id == ini_id))) == {"racked"}
        assert [(n.person_id, n.kind) for n in await s.scalars(select(Notification))] == [
            (me.id, "bulk_action_failed")]


async def test_a_job_runs_again_when_it_first_started_a_short_while_ago(db):
    job_id, _ = await _job(db, phase="commit", status="running")
    await _set(job_id, started_at=_ago(hours=1, minutes=55), progress_at=_ago(minutes=11))
    assert (await jobs.recover_stale(db)).requeued == [job_id]
    assert await run_once(get_sessionmaker()) is True
    assert (await _fresh(job_id)).status == "completed"


async def test_a_first_run_may_have_waited_in_the_queue_for_any_time(db):
    """Nothing of it was written yet, so there is nothing to undo."""
    job_id, _ = await _job(db, phase="commit")
    await _set(job_id, created_at=_ago(hours=5))
    assert await run_once(get_sessionmaker()) is True
    assert (await _fresh(job_id)).status == "completed"


@pytest.mark.parametrize("silent", [{"minutes": 11}, {"hours": 3}])
@pytest.mark.parametrize("kind", ["move_assets", "asset_bulk_update"])
async def test_a_dead_job_somebody_canceled_ends_canceled(db, kind, silent):
    """Its worker stopped before it saw the cancel. That is no failure, so nobody is told."""
    me = Person(first_name="Ada", last_name="Owner")
    db.add(me)
    await db.flush()
    job = ImportJob(kind=kind, filename="a.csv", phase="commit", status="running",
                    created_by=me.id, payload=[{"row": 2, "cells": {}}], cancel_requested=True,
                    started_at=_ago(hours=4), progress_at=_ago(**silent))
    db.add(job)
    await db.commit()

    await worker._recover(get_sessionmaker(), {"failed": False})

    row = await _fresh(job.id)
    assert (row.status, row.error) == ("cancelled", None)
    assert row.finished_at is not None
    assert row.payload == (None if kind == "asset_bulk_update" else [{"row": 2, "cells": {}}])
    assert await db.scalar(select(func.count()).select_from(Notification)) == 0
    assert await _claim() is None


async def test_the_owner_is_told_even_when_the_database_goes_right_after(db, monkeypatch):
    """The sweep has committed; its session is good for nothing more."""
    me = Person(first_name="Ada", last_name="Owner")
    db.add(me)
    await db.commit()
    job_id, _ = await _job(db, phase="commit", status="running")
    await _set(job_id, created_by=me.id, progress_at=_ago(hours=3))
    real = jobs.recover_stale

    async def then_gone(session, **kw):
        recovered = await real(session, **kw)

        async def gone(*args, **kwargs):
            raise RuntimeError("connection lost")
        session.execute = session.scalars = session.scalar = gone
        return recovered

    monkeypatch.setattr(worker, "recover_stale", then_gone)
    state = {"failed": False}
    await worker._recover(get_sessionmaker(), state)

    assert (await _fresh(job_id)).status == "failed" and state == {"failed": False}
    [notice] = await db.scalars(select(Notification))
    assert (notice.person_id, notice.kind) == (me.id, "bulk_action_failed")


async def test_beating_job_is_not_requeued(db):
    job_id, _ = await _job(db, status="running")
    await _set(job_id, progress_at=_ago(minutes=11))
    await jobs.beat(get_sessionmaker(), job_id)
    recovered = await jobs.recover_stale(db)
    assert (recovered.requeued, recovered.failed) == ([], [])
    assert (await _fresh(job_id)).status == "running"


@pytest.mark.parametrize("status", ["queued", "completed", "failed", "cancelled"])
async def test_beat_leaves_a_finished_job_alone(db, status):
    job_id, _ = await _job(db, status=status)
    before = _ago(minutes=11)
    await _set(job_id, progress_at=before)
    await jobs.beat(get_sessionmaker(), job_id)
    job = await _fresh(job_id)
    assert (job.status, job.progress_at) == (status, before)


async def test_beat_does_not_wait_for_the_jobs_own_transaction(db):
    job_id, _ = await _job(db, status="running")
    before = _ago(minutes=11)
    await _set(job_id, progress_at=before)
    async with get_sessionmaker()() as working:
        await working.scalar(select(ImportJob.id).where(ImportJob.id == job_id)
                             .with_for_update())
        await asyncio.wait_for(jobs.beat(get_sessionmaker(), job_id), timeout=2)
        # skipped, not written; but the sweep skips a locked row as well
        recovered = await jobs.recover_stale(db)
        assert (recovered.requeued, recovered.failed) == ([], [])
        await working.rollback()
    assert (await _fresh(job_id)).progress_at == before


async def test_a_long_job_is_not_started_twice(db, monkeypatch):
    """One slot works on a job that reports no progress for longer than the
    stale limit while the other slot sweeps: its beat keeps it out of the
    sweep. The first beat fails, which costs the job nothing."""
    monkeypatch.setattr(worker, "BEAT_SECONDS", 0.05, raising=False)
    job_id, _ = await _job(db)
    working, release = asyncio.Event(), asyncio.Event()
    real_process, real_beat, beats = worker.process_job, jobs.beat, []

    async def slow(session, job):
        working.set()
        await release.wait()
        await real_process(session, job)

    async def flaky(maker, beat_id):
        beats.append(beat_id)
        if len(beats) == 1:
            raise RuntimeError("db blip")
        await real_beat(maker, beat_id)

    monkeypatch.setattr(worker, "process_job", slow)
    monkeypatch.setattr(worker, "beat", flaky)
    task = asyncio.create_task(run_once(get_sessionmaker()))
    await asyncio.wait_for(working.wait(), 5)
    old = _ago(minutes=11)
    await _set(job_id, progress_at=old)

    async def beaten() -> bool:
        return (await _fresh(job_id)).progress_at > old

    assert await _until(beaten)
    assert (await jobs.recover_stale(db)).requeued == []
    release.set()
    assert await task is True
    assert (await _fresh(job_id)).status == "completed"
    assert set(beats) == {job_id}
    seen = len(beats)
    await asyncio.sleep(0.2)
    assert len(beats) == seen                                  # it stops with the job


async def test_rerun_of_an_interrupted_import_adds_no_second_copies(db, monkeypatch):
    """Rows with no serial get theirs once per job. Two of these share a
    name, so finding them again by name cannot tell them apart; the last row
    has no name at all."""
    monkeypatch.setattr(move_assets, "BATCH_SIZE", 2)
    content = (b"Serial Number,Asset Name,Source Rack\n,patch panel,R1\n,patch panel,R2\n"
               b",web-01,R3\nSN-W9,web-09,R4\n,,R5\n")
    job_id, ini_id = await _job(db, phase="commit", content=content,
                                options={"generate_serials": True})
    await _run_and_kill_after_first_batch(monkeypatch)
    job = await _fresh(job_id)
    assert (job.status, job.processed_rows) == ("running", 2)
    assert await db.scalar(select(func.count()).select_from(Asset)) == 2
    await _set(job_id, progress_at=_ago(minutes=11))

    assert (await jobs.recover_stale(db)).requeued == [job_id]
    assert await run_once(get_sessionmaker()) is True

    done = await _fresh(job_id)
    assert (done.status, done.total_rows) == ("completed", 5)
    async with get_sessionmaker()() as s:
        racks = dict((await s.execute(
            select(Asset.serial_number, InitiativeAsset.source_rack)
            .join(InitiativeAsset, InitiativeAsset.asset_id == Asset.id)
            .where(InitiativeAsset.initiative_id == ini_id))).all())
        assert await s.scalar(select(func.count()).select_from(Asset)) == 5
    # the first run settled every serial before it wrote a row
    kept = job.options["generated_serials"]
    assert set(kept) == {"2", "3", "4", "6"}
    assert done.options["generated_serials"] == kept
    assert racks == {kept["2"]: "R1", kept["3"]: "R2", kept["4"]: "R3", "sn-w9": "R4",
                     kept["6"]: "R5"}


async def test_a_check_stores_no_generated_serials(db):
    job_id, _ = await _job(db, content=b"Serial Number,Asset Name\n,patch panel\n",
                           options={"generate_serials": True})
    assert await run_once(get_sessionmaker()) is True
    assert (await _fresh(job_id)).options == {"generate_serials": True}


async def test_run_forever_survives_a_failing_recovery(db, monkeypatch, caplog):
    """The sweep for interrupted jobs fails on every pass: one line per
    outage, and the loop keeps claiming jobs."""
    monkeypatch.setattr("serversherpa.system.db_logging.install", lambda name: None)
    monkeypatch.setattr(worker, "RECOVER_SECONDS", 0.05, raising=False)
    calls = {"n": 0}

    async def broken(session, **kw):
        calls["n"] += 1
        raise RuntimeError("db blip")

    monkeypatch.setattr(worker, "recover_stale", broken)
    job_id, _ = await _job(db)
    with caplog.at_level(logging.WARNING, logger="serversherpa.imports.worker"):
        task = asyncio.create_task(worker.run_forever(poll_seconds=0.02))
        try:
            async def done() -> bool:
                return ((await _fresh(job_id)).status == "completed" and calls["n"] >= 3)

            assert await _until(done)
            assert not task.done()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert len([r for r in caplog.records if "interrupted" in r.getMessage()]) == 1


async def test_run_forever_survives_a_database_outage(db, monkeypatch, caplog):
    """Claiming fails for a while: one line per outage, and the loop is still there when the
    database is."""
    monkeypatch.setattr("serversherpa.system.db_logging.install", lambda name: None)
    calls = {"n": 0}
    real = worker.claim_next

    async def flaky(session):
        calls["n"] += 1
        if calls["n"] <= 3:
            raise OSError("connection refused")
        return await real(session)

    monkeypatch.setattr(worker, "claim_next", flaky)
    job_id, _ = await _job(db)
    with caplog.at_level(logging.WARNING, logger="serversherpa.imports.worker"):
        task = asyncio.create_task(worker.run_forever(poll_seconds=0.02))
        try:
            async def done() -> bool:
                assert not task.done(), "the worker stopped"
                return (await _fresh(job_id)).status == "completed"

            assert await _until(done)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert len([r for r in caplog.records if "import queue" in r.getMessage()]) == 1


async def test_nothing_is_recovered_while_paused(db, monkeypatch):
    monkeypatch.setattr("serversherpa.system.db_logging.install", lambda name: None)
    monkeypatch.setattr(worker, "RECOVER_SECONDS", 0.05, raising=False)
    polls = {"n": 0}

    async def paused(maker, state) -> bool:
        polls["n"] += 1
        return True

    monkeypatch.setattr("serversherpa.system.admin_config.poll_workers_paused", paused)
    job_id, _ = await _job(db, status="running")
    await _set(job_id, progress_at=_ago(minutes=11))
    task = asyncio.create_task(worker.run_forever(poll_seconds=0.02))
    try:
        async def polled() -> bool:
            return polls["n"] >= 10

        assert await _until(polled)
        assert (await _fresh(job_id)).status == "running"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_run_forever_survives_a_failing_sweep(db, monkeypatch):
    """A sweep that raises (a DB blip) is logged and skipped until the next
    hour: the loop keeps claiming jobs and never retries the sweep at once."""
    monkeypatch.setattr("serversherpa.system.db_logging.install", lambda name: None)
    calls = {"n": 0}

    async def broken_sweep(session, **kw):
        calls["n"] += 1
        raise RuntimeError("db blip")

    monkeypatch.setattr(worker, "sweep_stale", broken_sweep)
    job_id, _ = await _job(db)
    task = asyncio.create_task(worker.run_forever(poll_seconds=0.05))
    try:
        job = None
        for _ in range(100):
            await asyncio.sleep(0.05)
            job = await db.scalar(select(ImportJob).where(ImportJob.id == job_id)
                                  .execution_options(populate_existing=True))
            if job.status == "completed":
                break
        assert job.status == "completed"               # the queued job still ran
        await asyncio.sleep(0.2)                       # several more idle loops
        assert not task.done()                         # the failing sweep did not kill it
        assert calls["n"] == 1                         # and is not retried every loop
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_commit_keeps_the_clients_row_numbers_and_column_names(db):
    content = (b"Serial Number,Destination Rack\n"
               b"SN-W1,BJ08\nSN-W2,BJ09\n")
    job_id, ini_id = await _job(db, phase="commit", content=content, options={
        "header_row": 3, "only_rows": [5],
        "ft_names": {"Serial Number": "S/N", "Destination Rack": "Future Rack"}})
    assert await run_once(get_sessionmaker()) is True
    job = await db.get(ImportJob, job_id)
    assert job.status == "completed"
    assert [d["row"] for d in job.results["details"]] == [5]
    assoc = await db.scalar(select(InitiativeAsset).where(
        InitiativeAsset.initiative_id == ini_id))
    assert assoc.destination_rack == "BJ09"
    assert assoc.raw_ft == {"S/N": "SN-W2", "Future Rack": "BJ09"}
