"""labels/generate: engine (render_label), runner (process_run), jobs
(claim_next/requeue_stale), worker (run_once), enqueue_run, and a
migration/head smoke test.

Port of V2's process_label_generation_job (portal_routes.py) test
coverage, adapted for the deliberate V3 differences: a missing template
fails only that label type, unknown tokens land in error_summary instead
of being silently blanked, and labels live in generated_labels rather
than JSON on the roster row."""

import asyncio
import contextlib
import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import event, func, select, text, update
from sqlalchemy.exc import IntegrityError

from serversherpa.db.engine import get_engine, get_sessionmaker
from serversherpa.db.models import (
    Asset, AssetModel, Container, GeneratedLabel, Initiative, InitiativeAsset,
    LabelGenerationRun, LabelTemplate, LabelVocab, Notification, Person, Site,
)
from serversherpa.labels.generate import (
    InvalidLabelTypes, InvalidTemplates, RunActive, enqueue_run, entity_for_type)
from serversherpa.labels.generate.engine import render_label
from serversherpa.labels.generate.jobs import STALE_MINUTES, claim_next, requeue_stale
from serversherpa.labels.generate import runner as runner_module
from serversherpa.labels.generate import values as values_module
from serversherpa.labels.generate import worker
from serversherpa.labels.generate.runner import process_run
from serversherpa.labels.generate.staleness import out_of_date_ids

# ── seeding helper ────────────────────────────────────────────────────

CODE_TEMPLATE_BODY = "{asset_id}|{asset_name}|{make_model}"


async def _seed_initiative(db, *, n_assets=3, top_template=True, destination_site=True,
                           model_name="Nexus 9336C", legacy_base=9000):
    person = Person(first_name="Rae", last_name="Requester")
    origin = Site(name="NAP7")
    db.add_all([person, origin])
    await db.flush()
    destination = None
    if destination_site:
        destination = Site(name="NAP11")
        db.add(destination)
        await db.flush()

    initiative = Initiative(
        name="NAP11 Migration", initiative_type="move", status="planned",
        origin_site_id=origin.id, destination_site_id=destination.id if destination else None,
        scheduled_start=datetime(2026, 9, 15, 18, 0, tzinfo=UTC))
    db.add(initiative)
    await db.flush()

    model = AssetModel(make="Cisco", model=model_name)
    db.add(model)
    await db.flush()

    assets = []
    for i in range(n_assets):
        asset = Asset(legacy_id=legacy_base + i, name=f"asset-{i}", serial_number=f"SN-{i}",
                      model_id=model.id)
        db.add(asset)
        assets.append(asset)
    await db.flush()
    for i, asset in enumerate(assets):
        db.add(InitiativeAsset(
            initiative_id=initiative.id, asset_id=asset.id, source_rack=f"NAP7 R{i}",
            source_ru=Decimal(str(10 + i)), destination_rack=f"NAP11 R{i}",
            destination_ru=Decimal(str(20 + i))))

    template = None
    if top_template:
        template = LabelTemplate(
            name=f"top-tpl-{uuid.uuid4()}", label_type="top", size_key="4x2", dpi_key="203",
            language_key="zpl", kind="code", code=CODE_TEMPLATE_BODY)
        db.add(template)
    await db.commit()
    return initiative, person, assets, template


def _queued_run(initiative_id, requested_by, *, label_types=("top",), notify=False,
               regenerate_existing=False, dpi_key="203"):
    # 203: the DPI every seeded template here prints at (a run only uses
    # templates at its own DPI)
    return LabelGenerationRun(
        initiative_id=initiative_id, label_types=list(label_types),
        regenerate_existing=regenerate_existing, requested_by=requested_by,
        notify=notify, status="running", started_at=datetime.now(UTC), dpi_key=dpi_key)


async def _add_containers(db, initiative, names, *, archived=False):
    """Containers on the initiative — the roster a container label type
    walks. `archived=True` stamps `archived_at` so the archived-container
    exclusion can be proved."""
    containers = []
    for name in names:
        container = Container(
            name=name, initiative_id=initiative.id, label_tag="priority",
            archived_at=datetime.now(UTC) if archived else None)
        db.add(container)
        containers.append(container)
    await db.commit()
    return containers


async def _seed_template(db, *, label_type, code="{container_name}"):
    """A global (no site links) active code template of one label type,
    so `select_template` auto-matches it for that type."""
    template = LabelTemplate(
        name=f"{label_type}-tpl-{uuid.uuid4()}", label_type=label_type, size_key="4x2",
        dpi_key="203", language_key="zpl", kind="code", code=code)
    db.add(template)
    await db.commit()
    return template


# ── engine.render_label ────────────────────────────────────────────

def _code_template(code="{asset_id} {mystery}"):
    return LabelTemplate(name="engine-code", label_type="top", size_key="4x2", dpi_key="203",
                         language_key="zpl", kind="code", code=code)


def _design_template():
    design = {"size": {"w": 4, "h": 2}, "elements": [
        {"id": "e1", "type": "text", "x": 0, "y": 0, "w": 4, "h": 1, "rotation": 0,
         "content": "{asset_id} {mystery}", "fontSizePt": 10, "align": "left"},
    ]}
    return LabelTemplate(name="engine-design", label_type="top", size_key="4x2", dpi_key="203",
                         language_key="zpl", kind="design", design=design)


SIZE_META = {"width_in": 4, "height_in": 2}
DPI_META = {"dots": 203}


def test_render_label_code_kind_substitutes_and_reports_unknown():
    code, unknown = render_label(_code_template(), {"asset_id": "10482"},
                                 size_meta=SIZE_META, dpi_meta=DPI_META, language_key="zpl")
    assert code == "10482 "
    assert unknown == {"mystery"}


def test_render_label_design_kind_compiles_and_reports_unknown():
    code, unknown = render_label(_design_template(), {"asset_id": "10482"},
                                 size_meta=SIZE_META, dpi_meta=DPI_META, language_key="zpl")
    assert "^XA" in code and "10482" in code
    assert unknown == {"mystery"}


def test_render_label_no_unknown_tokens_when_all_resolved():
    _, unknown = render_label(_code_template("{asset_id}"), {"asset_id": "10482"},
                              size_meta=SIZE_META, dpi_meta=DPI_META, language_key="zpl")
    assert unknown == set()


# ── runner.process_run ──────────────────────────────────────────────

async def test_runner_counters_across_types_incl_missing_template(db):
    initiative, person, assets, template = await _seed_initiative(db, n_assets=3)
    run = _queued_run(initiative.id, person.id, label_types=["top", "rail"])
    db.add(run)
    await db.commit()

    status = await process_run(db, run, sessionmaker=get_sessionmaker())

    assert status == "completed"
    await db.refresh(run)
    assert run.total == 6 and run.processed == 6
    assert run.generated == 3          # top: 3 assets, real template
    assert run.errors == 3             # rail: 3 assets, no template
    assert run.skipped == 0
    assert run.error_summary.get("no_template:rail") == 3
    assert run.status == "completed" and run.finished_at is not None
    assert run.current_label_type is None and run.current_item is None
    rail_errors = [d for d in run.error_details if d["label_type"] == "rail"]
    assert len(rail_errors) == 3
    assert rail_errors[0]["type"] == "no_template"
    assert rail_errors[0]["message"] == "No active template for rail"

    rows = (await db.execute(select(GeneratedLabel).where(
        GeneratedLabel.label_type == "top"))).scalars().all()
    assert len(rows) == 3
    codes = sorted(r.code for r in rows)
    assert codes == ["9000|asset-0|Cisco Nexus 9336C", "9001|asset-1|Cisco Nexus 9336C",
                     "9002|asset-2|Cisco Nexus 9336C"]
    assert all(r.template_id == template.id and r.template_version == template.version
              for r in rows)
    assert all(r.initiative_id == initiative.id and r.run_id == run.id for r in rows)


async def test_runner_skips_existing_current_label_unless_regenerate(db):
    initiative, person, assets, template = await _seed_initiative(db, n_assets=2)
    run = _queued_run(initiative.id, person.id, label_types=["top"])
    db.add(run)
    await db.commit()
    await process_run(db, run, sessionmaker=get_sessionmaker())
    await db.refresh(run)
    assert run.generated == 2 and run.skipped == 0

    run2 = _queued_run(initiative.id, person.id, label_types=["top"])
    db.add(run2)
    await db.commit()
    await process_run(db, run2, sessionmaker=get_sessionmaker())
    await db.refresh(run2)
    assert run2.generated == 0 and run2.skipped == 2      # nothing changed -> all skipped

    run3 = _queued_run(initiative.id, person.id, label_types=["top"],
                       regenerate_existing=True)
    db.add(run3)
    await db.commit()
    await process_run(db, run3, sessionmaker=get_sessionmaker())
    await db.refresh(run3)
    assert run3.generated == 2 and run3.skipped == 0       # regenerate forces re-render

    rows = (await db.execute(select(GeneratedLabel).where(
        GeneratedLabel.label_type == "top"))).scalars().all()
    assert len(rows) == 2                                   # upsert, not duplicate rows
    assert all(r.run_id == run3.id for r in rows)            # last run to touch them


async def test_a_server_edited_during_a_run_reads_as_out_of_date(db, monkeypatch):
    """The run reads its roster once, so a server moved to another rack while
    it is going still gets the old rack's label. It is stored with the values
    it was printed from, never as a match for the new rack: reading it says
    out of date, and the next run replaces only that one."""
    monkeypatch.setattr(runner_module, "BATCH_SIZE", 1)
    initiative, person, assets, template = await _seed_initiative(db, n_assets=2)
    template.code = "{asset_id}|{destination_raw}"
    await db.commit()
    moved_id = assets[1].id
    real_upsert = runner_module._upsert_labels
    edits = 0

    async def move_the_server():
        async with get_sessionmaker()() as other:
            row = await other.scalar(select(InitiativeAsset).where(
                InitiativeAsset.asset_id == moved_id))
            row.destination_rack = "NAP11 NEW"
            await other.commit()

    async def upsert_then_edit(*args, **kwargs):
        nonlocal edits
        await real_upsert(*args, **kwargs)
        if not edits:                       # after the first label, before the second
            edits += 1
            await move_the_server()

    monkeypatch.setattr(runner_module, "_upsert_labels", upsert_then_edit)
    run = _queued_run(initiative.id, person.id)
    db.add(run)
    await db.commit()
    assert await process_run(db, run, sessionmaker=get_sessionmaker()) == "completed"
    monkeypatch.undo()
    assert edits == 1

    async with get_sessionmaker()() as reader:
        labels = {row.entity_id: row for row in await reader.scalars(select(GeneratedLabel))}
        label = labels[moved_id]
        assert (label.code, label.values["destination_raw"]) == ("9001|NAP11 R1", "NAP11 R1")
        assert await out_of_date_ids(reader, list(labels.values())) == {label.id}

    async with get_sessionmaker()() as session:
        again = _queued_run(initiative.id, person.id)
        session.add(again)
        await session.commit()
        assert await process_run(session, again, sessionmaker=get_sessionmaker()) == "completed"
        assert (again.generated, again.skipped) == (1, 1)
    async with get_sessionmaker()() as reader:
        labels = (await reader.scalars(select(GeneratedLabel))).all()
        assert sorted(row.code for row in labels) == ["9000|NAP11 R0", "9001|NAP11 NEW"]
        assert await out_of_date_ids(reader, labels) == set()


async def test_runner_per_asset_exception_is_recorded_and_run_continues(db):
    # The failure is injected into the ASSET value builder itself. The
    # runner now calls `values_for_row` (which dispatches asset vs
    # container rows), so patching the runner module's own namespace no
    # longer reaches the asset path — patch `values.placeholder_values`,
    # which `values_for_row` looks up at call time. Same injection, same
    # assertions.
    initiative, person, assets, template = await _seed_initiative(db, n_assets=3)
    boom_asset_id = assets[1].id
    real = values_module.placeholder_values

    def flaky(row, *args, **kwargs):
        if row.asset_id == boom_asset_id:
            raise ValueError("boom")
        return real(row, *args, **kwargs)

    run = _queued_run(initiative.id, person.id, label_types=["top"])
    db.add(run)
    await db.commit()

    values_module.placeholder_values = flaky
    try:
        status = await process_run(db, run, sessionmaker=get_sessionmaker())
    finally:
        values_module.placeholder_values = real

    assert status == "completed"
    await db.refresh(run)
    assert run.generated == 2 and run.errors == 1 and run.skipped == 0
    assert run.error_summary.get("ValueError") == 1
    bad = [d for d in run.error_details if d["type"] == "ValueError"]
    assert len(bad) == 1 and bad[0]["message"] == "boom" and bad[0]["label_type"] == "top"


async def test_runner_db_failure_on_one_asset_does_not_lose_other_writes_in_batch(db):
    """A REAL failing statement (not a pure-Python exception) for one
    asset must not roll back the OTHER assets' already-executed upserts
    in the same in-flight batch. `_upsert_labels` runs inside its own
    SAVEPOINT (db.begin_nested()) for exactly this reason, for the batch
    and again for each label when the batch is refused — an earlier
    version called Session.rollback() on the whole session instead, which
    discarded every upsert already queued in the batch while `generated`
    kept counting them, so the run reported labels that were never
    written.

    The failure is injected by making `render_label` return a None code
    for one asset — `code` is NOT NULL on generated_labels, so the REAL
    `_upsert_labels` (not a stand-in) hits a genuine IntegrityError inside
    its own db.begin_nested() block. Assert run.generated == the REAL row
    count, not just that the run finishes 'completed'."""
    initiative, person, assets, template = await _seed_initiative(db, n_assets=3)
    real_render = runner_module.render_label

    def flaky_render(template, values, **kwargs):
        code, unknown = real_render(template, values, **kwargs)
        if values.get("asset_id") == "9001":            # assets[1]'s legacy_id
            return None, unknown                         # code NOT NULL -> real DB failure
        return code, unknown

    run = _queued_run(initiative.id, person.id, label_types=["top"])
    db.add(run)
    await db.commit()

    runner_module.render_label = flaky_render
    try:
        status = await process_run(db, run, sessionmaker=get_sessionmaker())
    finally:
        runner_module.render_label = real_render

    assert status == "completed"
    await db.refresh(run)
    assert run.generated == 2 and run.errors == 1
    rows = (await db.execute(select(GeneratedLabel).where(
        GeneratedLabel.label_type == "top"))).scalars().all()
    assert len(rows) == run.generated == 2                 # the load-bearing assertion
    assert {r.entity_id for r in rows} == {assets[0].id, assets[2].id}


async def test_runner_error_message_capped_at_500_chars(db):
    initiative, person, assets, template = await _seed_initiative(db, n_assets=1)
    real_render = runner_module.render_label

    def flaky_render(*args, **kwargs):
        raise ValueError("x" * 1000)

    runner_module.render_label = flaky_render
    try:
        run = _queued_run(initiative.id, person.id, label_types=["top"])
        db.add(run)
        await db.commit()
        await process_run(db, run, sessionmaker=get_sessionmaker())
    finally:
        runner_module.render_label = real_render

    await db.refresh(run)
    assert run.errors == 1
    message = run.error_details[0]["message"]
    assert len(message) == 500 and message == "x" * 500


async def test_runner_reports_unknown_tokens_without_failing_the_label(db):
    """Two assets both hit the SAME unknown token — error_summary must
    stay at 1 ('counted once per run', spec §Worker), not accumulate one
    per occurrence. A single-asset version of this test would pass even
    if the runner incremented per occurrence (1 == 1 either way)."""
    initiative, person, assets, _tpl = await _seed_initiative(db, n_assets=2, top_template=False)
    template = LabelTemplate(
        name=f"unknown-tok-{uuid.uuid4()}", label_type="top", size_key="4x2", dpi_key="203",
        language_key="zpl", kind="code", code="{asset_id} {totally_made_up}")
    db.add(template)
    await db.commit()

    run = _queued_run(initiative.id, person.id, label_types=["top"])
    db.add(run)
    await db.commit()
    status = await process_run(db, run, sessionmaker=get_sessionmaker())

    assert status == "completed"
    await db.refresh(run)
    assert run.generated == 2 and run.errors == 0              # unknown token doesn't fail it
    assert run.error_summary.get("unknown_token:totally_made_up") == 1
    rows = (await db.execute(select(GeneratedLabel))).scalars().all()
    assert sorted(r.code for r in rows) == ["9000 ", "9001 "]  # unresolved token -> ""


async def test_runner_error_details_cap_at_50_but_errors_count_all(db):
    """> 50 errors in one run: error_details keeps only the first 50
    (spec §Data), but the `errors` counter and error_summary tally the
    REAL total. 60 assets, requested type has no template so every one
    is an error."""
    initiative, person, assets, _tpl = await _seed_initiative(
        db, n_assets=60, top_template=False)
    run = _queued_run(initiative.id, person.id, label_types=["top"])
    db.add(run)
    await db.commit()

    status = await process_run(db, run, sessionmaker=get_sessionmaker())

    assert status == "completed"
    await db.refresh(run)
    assert run.errors == 60
    assert run.error_summary.get("no_template:top") == 60
    assert len(run.error_details) == 50


async def test_runner_notifies_labels_ready_kind(db):
    initiative, person, assets, template = await _seed_initiative(db, n_assets=1)
    run = _queued_run(initiative.id, person.id, label_types=["top"], notify=True)
    db.add(run)
    await db.commit()
    await process_run(db, run, sessionmaker=get_sessionmaker())

    note = await db.scalar(select(Notification).where(Notification.person_id == person.id))
    assert note is not None and note.kind == "labels_ready"
    assert note.link == f"/labels/generate?run={run.id}"
    assert note.payload == {"run_id": str(run.id)}
    assert note.body == "NAP11 Migration"


async def test_runner_marks_failed_on_unexpected_error_and_notifies(db):
    initiative, person, assets, template = await _seed_initiative(db, n_assets=1)
    run = _queued_run(initiative.id, person.id, label_types=["top"], notify=True)
    db.add(run)
    await db.commit()
    run_id = run.id
    person_id = person.id            # process_run's failure path rolls `db` back
                                     # (see runner.py docstring), which expires
                                     # every ORM object in this session — read
                                     # plain ids out BEFORE calling it.

    async def boom_load_roster(*args, **kwargs):
        raise RuntimeError("db exploded")

    orig = runner_module.load_roster
    runner_module.load_roster = boom_load_roster
    try:
        status = await process_run(db, run, sessionmaker=get_sessionmaker())
    finally:
        runner_module.load_roster = orig

    assert status == "failed"
    async with get_sessionmaker()() as fresh:
        row = await fresh.get(LabelGenerationRun, run_id)
        assert row.status == "failed" and "db exploded" in row.error
        note = await fresh.scalar(select(Notification).where(
            Notification.person_id == person_id))
        assert note is not None and note.kind == "labels_failed"
        assert "db exploded" in note.body


async def test_runner_cancel_mid_run_via_second_session(db, monkeypatch):
    monkeypatch.setattr(runner_module, "BATCH_SIZE", 1)
    # enough assets that the poller reliably wins the race to set
    # cancel_requested before the runner (now faster: no more per-asset
    # SELECT, see _load_existing_for_type) finishes all of them on its own.
    initiative, person, assets, template = await _seed_initiative(db, n_assets=80)
    run = _queued_run(initiative.id, person.id, label_types=["top"], notify=True)
    db.add(run)
    await db.commit()
    run_id = run.id

    task = asyncio.create_task(process_run(db, run, sessionmaker=get_sessionmaker()))
    try:
        poller = get_sessionmaker()()
        try:
            for _ in range(200):
                await asyncio.sleep(0.02)
                processed = await poller.scalar(
                    select(LabelGenerationRun.processed).where(LabelGenerationRun.id == run_id))
                if processed and processed >= 1:
                    break
            assert processed and processed >= 1, "runner never reached its first batch commit"
            await poller.execute(
                text("UPDATE label_generation_runs SET cancel_requested = true WHERE id = :id"),
                {"id": run_id})
            await poller.commit()
        finally:
            await poller.close()
        status = await asyncio.wait_for(task, timeout=10)
    finally:
        if not task.done():
            task.cancel()

    assert status == "canceled"
    async with get_sessionmaker()() as fresh:
        row = await fresh.get(LabelGenerationRun, run_id)
        assert row.status == "canceled" and row.finished_at is not None
        assert row.processed < row.total                  # stopped before finishing all 80
        # a user-requested cancel is not a failure — no labels_failed (or
        # any other) inbox row, even though notify=True was requested.
        assert await fresh.scalar(select(Notification).where(
            Notification.person_id == person.id)) is None


# ── writing labels in batches (SS-553) ──────────────────────────────

@contextlib.contextmanager
def label_inserts():
    """The INSERT statements on generated_labels run inside the block."""
    statements: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO generated_labels"):
            statements.append(statement)

    engine = get_engine().sync_engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record)


async def _label_count(db) -> int:
    return await db.scalar(select(func.count()).select_from(GeneratedLabel))


@pytest.mark.parametrize(("batch_size", "statements"), [(200, 1), (10, 3)])
async def test_a_batch_is_one_statement(db, monkeypatch, batch_size, statements):
    monkeypatch.setattr(runner_module, "BATCH_SIZE", batch_size)
    initiative, person, *_ = await _seed_initiative(db, n_assets=25)
    run = _queued_run(initiative.id, person.id)
    db.add(run)
    await db.commit()
    with label_inserts() as inserts:
        assert await process_run(db, run, sessionmaker=get_sessionmaker()) == "completed"
    assert len(inserts) == statements
    assert (run.processed, run.generated, run.errors) == (25, 25, 0)
    assert await _label_count(db) == 25


async def test_a_batch_can_span_label_types(db):
    """Each label keeps its own type's template, and the next run finds every
    one of them current."""
    initiative, person, assets, top = await _seed_initiative(db, n_assets=3)
    front = await _seed_template(db, label_type="front", code="F {asset_id}")
    first, second = (_queued_run(initiative.id, person.id, label_types=["top", "front"])
                     for _ in range(2))
    db.add(first)
    await db.commit()
    with label_inserts() as inserts:
        assert await process_run(db, first, sessionmaker=get_sessionmaker()) == "completed"
    assert len(inserts) == 1
    labels = (await db.scalars(select(GeneratedLabel))).all()
    assert {(row.entity_id, row.label_type, row.template_id, row.code) for row in labels} == {
        *((asset.id, "top", top.id, f"{asset.legacy_id}|{asset.name}|Cisco Nexus 9336C")
          for asset in assets),
        *((asset.id, "front", front.id, f"F {asset.legacy_id}") for asset in assets)}

    db.add(second)
    await db.commit()
    with label_inserts() as inserts:
        assert await process_run(db, second, sessionmaker=get_sessionmaker()) == "completed"
    assert (second.generated, second.skipped) == (0, 6)
    assert inserts == []


def _refuse(monkeypatch, *asset_ids):
    """Postgres will refuse these assets' labels: text can't hold a NUL."""
    real = runner_module.render_label

    def render(template, values, **kwargs):
        code, unknown = real(template, values, **kwargs)
        return (f"{code}\x00" if values["asset_id"] in asset_ids else code), unknown

    monkeypatch.setattr(runner_module, "render_label", render)


async def test_one_refused_label_costs_only_itself(db, monkeypatch):
    initiative, person, assets, _ = await _seed_initiative(db, n_assets=12)
    _refuse(monkeypatch, "9005")
    run = _queued_run(initiative.id, person.id)
    db.add(run)
    await db.commit()
    with label_inserts() as inserts:
        assert await process_run(db, run, sessionmaker=get_sessionmaker()) == "completed"
    assert len(inserts) == 1 + 12                       # the batch, then one by one
    assert (run.processed, run.generated, run.errors) == (12, 11, 1)
    (error,) = run.error_details
    assert (error["item"], error["label_type"]) == ("SN-5", "top")
    assert run.error_summary == {error["type"]: 1}
    assert "invalid byte sequence" in error["message"]
    written = set(await db.scalars(select(GeneratedLabel.entity_id)))
    assert written == {asset.id for asset in assets} - {assets[5].id}


async def test_a_refused_batch_is_logged_without_what_the_labels_say(db, monkeypatch, caplog):
    """Once, not once per label. The error itself holds the SQL and the
    labels' values, so only its type is logged."""
    initiative, person, *_ = await _seed_initiative(db, n_assets=12)
    _refuse(monkeypatch, "9005")
    run = _queued_run(initiative.id, person.id)
    db.add(run)
    await db.commit()
    with caplog.at_level(logging.INFO, logger=runner_module.logger.name):
        assert await process_run(db, run, sessionmaker=get_sessionmaker()) == "completed"
    (warning,) = [r for r in caplog.records if r.name == runner_module.logger.name]
    assert warning.levelno == logging.WARNING
    (error_type,) = run.error_summary
    assert error_type in warning.getMessage() and "12 label(s)" in warning.getMessage()
    assert "Nexus 9336C" not in caplog.text                  # every label prints it
    assert "INSERT" not in caplog.text


async def test_error_rows_are_in_roster_order(db, monkeypatch):
    """A refused label is only known at the end of the batch. Its error row
    still goes before those of later assets, so the cap drops the same ones."""
    monkeypatch.setattr(runner_module, "ERROR_DETAILS_MAX", 4)
    initiative, person, *_ = await _seed_initiative(db, n_assets=7)
    _refuse(monkeypatch, "9001", "9002", "9004", "9006")
    render = runner_module.render_label

    def render_or_fail(template, values, **kwargs):
        if values["asset_id"] in ("9000", "9003", "9005"):
            raise ValueError("boom")
        return render(template, values, **kwargs)

    monkeypatch.setattr(runner_module, "render_label", render_or_fail)
    run = _queued_run(initiative.id, person.id)
    db.add(run)
    await db.commit()
    assert await process_run(db, run, sessionmaker=get_sessionmaker()) == "completed"
    assert (run.generated, run.errors) == (0, 7)
    assert [error["item"] for error in run.error_details] == ["SN-0", "SN-1", "SN-2", "SN-3"]


async def test_regenerate_replaces_every_field(db):
    initiative, person, _, template = await _seed_initiative(db, n_assets=5)
    template.code = "{asset_id}|{destination_raw}"
    first = _queued_run(initiative.id, person.id)
    db.add(first)
    await db.commit()
    assert await process_run(db, first, sessionmaker=get_sessionmaker()) == "completed"
    before = {row.entity_id: row for row in await db.scalars(select(GeneratedLabel))}

    template.code, template.version = "v2 {asset_id}|{destination_raw}", template.version + 1
    await db.execute(update(InitiativeAsset).values(destination_rack="NAP11 NEW"))
    await db.execute(update(GeneratedLabel).values(stale=True))
    second = _queued_run(initiative.id, person.id, regenerate_existing=True)
    db.add(second)
    await db.commit()
    assert await process_run(db, second, sessionmaker=get_sessionmaker()) == "completed"
    assert second.generated == 5

    async with get_sessionmaker()() as reader:
        after = {row.entity_id: row for row in await reader.scalars(select(GeneratedLabel))}
    assert {row.id for row in after.values()} == {row.id for row in before.values()}
    for entity_id, row in after.items():
        assert row.code == f"v2 {row.values['asset_id']}|NAP11 NEW"
        assert row.values["destination_raw"] == "NAP11 NEW"
        assert row.values["asset_id"] == before[entity_id].values["asset_id"]
        assert row.template_version == template.version
        assert (row.run_id, row.stale) == (second.id, False)
        assert row.generated_at > before[entity_id].generated_at


async def test_cancel_keeps_the_written_batch(db, monkeypatch):
    monkeypatch.setattr(runner_module, "BATCH_SIZE", 10)
    initiative, person, *_ = await _seed_initiative(db, n_assets=25)
    run = _queued_run(initiative.id, person.id)
    run.cancel_requested = True                 # looked at after each batch
    db.add(run)
    await db.commit()
    assert await process_run(db, run, sessionmaker=get_sessionmaker()) == "canceled"
    assert (run.processed, run.generated) == (10, 10)
    assert await _label_count(db) == 10


# ── jobs.claim_next / requeue_stale ─────────────────────────────────

async def test_claim_next_oldest_first_skip_locked_and_requeue_stale(db):
    initiative, person, assets, template = await _seed_initiative(db, n_assets=1)
    r1 = LabelGenerationRun(initiative_id=initiative.id, label_types=["top"],
                            requested_by=person.id, status="queued")
    db.add(r1)
    await db.commit()

    initiative2, person2, *_ = await _seed_initiative(
        db, n_assets=1, model_name="Nexus 9336C-2", legacy_base=9100)
    r2 = LabelGenerationRun(initiative_id=initiative2.id, label_types=["top"],
                            requested_by=person2.id, status="queued")
    db.add(r2)
    await db.commit()

    claimed = await claim_next(db)
    assert claimed.id == r1.id and claimed.status == "running" and claimed.started_at is not None
    assert claimed.heartbeat_at is not None and claimed.worker_id      # claim stamps both
    assert (await claim_next(db)).id == r2.id
    assert await claim_next(db) is None

    # staleness is judged on heartbeat_at (bumped at every batch flush),
    # not started_at — a long-running-but-still-progressing run must
    # never be swept just because it started long ago.
    stale = await db.get(LabelGenerationRun, r1.id)
    old = datetime.now(UTC) - timedelta(minutes=STALE_MINUTES + 1)
    stale.started_at, stale.heartbeat_at = old, old
    await db.commit()
    assert await requeue_stale(db) == 1
    await db.refresh(stale)
    assert stale.status == "queued" and stale.started_at is None
    assert stale.heartbeat_at is None and stale.worker_id is None
    fresh_r2 = await db.get(LabelGenerationRun, r2.id)
    assert fresh_r2.status == "running"                     # not stale — untouched

    # a run with a fresh heartbeat is never swept even if started_at is
    # old (a long roster still actively making progress).
    still_going = await db.get(LabelGenerationRun, r2.id)
    still_going.started_at = old
    still_going.heartbeat_at = datetime.now(UTC)
    await db.commit()
    assert await requeue_stale(db) == 0
    await db.refresh(still_going)
    assert still_going.status == "running"

    # absent a heartbeat entirely (an older worker build that claimed but
    # never wrote one), staleness falls back to started_at.
    no_heartbeat = await db.get(LabelGenerationRun, r2.id)
    no_heartbeat.heartbeat_at = None
    no_heartbeat.started_at = old
    await db.commit()
    assert await requeue_stale(db) == 1
    await db.refresh(no_heartbeat)
    assert no_heartbeat.status == "queued"


async def kill_connection(session):
    """End the session's connection from the server's side, as a Postgres
    restart does, and wait until the server has."""
    pid = await session.scalar(text("SELECT pg_backend_pid()"))
    async with get_sessionmaker()() as other:
        assert await other.scalar(text("SELECT pg_terminate_backend(:pid, 5000)"), {"pid": pid})


async def test_a_lost_connection_fails_the_run_with_its_own_error(db, monkeypatch):
    """Not one error per asset until the session refuses to go on."""
    initiative, person, *_ = await _seed_initiative(db, n_assets=3)
    run = _queued_run(initiative.id, person.id)
    db.add(run)
    await db.commit()
    run_id, upserts = run.id, 0
    real_upsert = runner_module._upsert_labels

    async def lose_the_connection(session, labels):
        nonlocal upserts
        upserts += 1
        await kill_connection(session)
        await real_upsert(session, labels)

    monkeypatch.setattr(runner_module, "_upsert_labels", lose_the_connection)
    assert await process_run(db, run, sessionmaker=get_sessionmaker()) == "failed"
    assert upserts == 1
    async with get_sessionmaker()() as fresh:
        row = await fresh.get(LabelGenerationRun, run_id)
        assert row.status == "failed" and "connection is closed" in row.error


async def test_a_connection_lost_while_writing_one_by_one_fails_the_run(db, monkeypatch):
    """The batch is refused, and the connection goes at the second label."""
    initiative, person, *_ = await _seed_initiative(db, n_assets=4)
    _refuse(monkeypatch, "9000")
    run = _queued_run(initiative.id, person.id)
    db.add(run)
    await db.commit()
    run_id, sizes = run.id, []
    real_upsert = runner_module._upsert_labels

    async def lose_the_connection(session, labels):
        sizes.append(len(labels))
        if len(sizes) == 3:
            await kill_connection(session)
        await real_upsert(session, labels)

    monkeypatch.setattr(runner_module, "_upsert_labels", lose_the_connection)
    assert await process_run(db, run, sessionmaker=get_sessionmaker()) == "failed"
    assert sizes == [4, 1, 1]
    async with get_sessionmaker()() as fresh:
        row = await fresh.get(LabelGenerationRun, run_id)
        assert row.status == "failed" and "connection is closed" in row.error
        assert await _label_count(fresh) == 0


# ── worker.run_once ──────────────────────────────────────────────────

async def test_run_once_end_to_end(db):
    initiative, person, assets, template = await _seed_initiative(db, n_assets=2)
    run = LabelGenerationRun(initiative_id=initiative.id, label_types=["top"],
                             requested_by=person.id, status="queued", dpi_key="203")
    db.add(run)
    await db.commit()
    run_id = run.id

    assert await worker.run_once(get_sessionmaker()) is True
    async with get_sessionmaker()() as fresh:
        row = await fresh.get(LabelGenerationRun, run_id)
        assert row.status == "completed" and row.generated == 2
    assert await worker.run_once(get_sessionmaker()) is False       # queue empty


# ── enqueue_run ──────────────────────────────────────────────────────

async def test_enqueue_run_rejects_empty_types(db):
    initiative, person, *_ = await _seed_initiative(db, n_assets=1)
    with pytest.raises(InvalidLabelTypes) as exc:
        await enqueue_run(db, initiative_id=initiative.id, label_types=[],
                          regenerate_existing=False, requested_by=person.id, notify=False)
    assert exc.value.problems == []


@pytest.mark.parametrize("key", ["container", "container_info"])
async def test_container_types_can_now_be_enqueued(db, key):
    """`container` and (since migration 0066) `container_info` are active
    vocab types. Phase two taught the runner to pick a roster per label
    type (`entity_for_type`), so the gate that used to reject these two
    is gone — they enqueue exactly like any other active type."""
    initiative, person, assets, template = await _seed_initiative(db, n_assets=1)
    if await db.get(LabelVocab, ("type", key)) is None:
        db.add(LabelVocab(kind="type", key=key, label=key, is_active=True))
    await db.commit()
    assert (await db.get(LabelVocab, ("type", key))).is_active is True
    run = await enqueue_run(db, initiative_id=initiative.id, label_types=["top", key],
                            regenerate_existing=False, requested_by=person.id, notify=False)
    assert list(run.label_types) == ["top", key]


async def test_enqueue_run_rejects_unknown_types(db):
    initiative, person, *_ = await _seed_initiative(db, n_assets=1)
    with pytest.raises(InvalidLabelTypes) as exc:
        await enqueue_run(db, initiative_id=initiative.id, label_types=["top", "not_a_type"],
                          regenerate_existing=False, requested_by=person.id, notify=False)
    assert exc.value.problems == ["not_a_type"]


async def test_enqueue_run_rejects_inactive_type(db):
    from serversherpa.db.models import LabelVocab

    initiative, person, *_ = await _seed_initiative(db, n_assets=1)
    # `rail` is a real asset type; deactivating it makes it "unknown" to a run.
    row = await db.get(LabelVocab, ("type", "rail"))
    row.is_active = False
    await db.commit()
    with pytest.raises(InvalidLabelTypes) as exc:
        await enqueue_run(db, initiative_id=initiative.id, label_types=["rail"],
                          regenerate_existing=False, requested_by=person.id, notify=False)
    assert exc.value.problems == ["rail"]


async def test_enqueue_run_queues_and_rejects_second_active_run(db):
    initiative, person, *_ = await _seed_initiative(db, n_assets=1)
    run = await enqueue_run(db, initiative_id=initiative.id, label_types=["top", "top"],
                            regenerate_existing=True, requested_by=person.id, notify=True)
    assert run.status == "queued" and run.label_types == ["top"]        # de-duped
    assert run.regenerate_existing is True and run.notify is True

    with pytest.raises(RunActive) as exc:
        await enqueue_run(db, initiative_id=initiative.id, label_types=["front"],
                          regenerate_existing=False, requested_by=person.id, notify=False)
    assert exc.value.run_id == run.id


# ── enqueue_run template_overrides ───────────────────────────────────

async def test_enqueue_run_stores_valid_template_override(db):
    initiative, person, assets, template = await _seed_initiative(db, n_assets=1)
    run = await enqueue_run(
        db, initiative_id=initiative.id, label_types=["top"], regenerate_existing=False,
        requested_by=person.id, notify=False, dpi_key="203",
        template_overrides={"top": str(template.id)})
    assert run.template_overrides == {"top": str(template.id)}


async def test_enqueue_run_rejects_override_key_not_in_label_types(db):
    initiative, person, assets, template = await _seed_initiative(db, n_assets=1)
    with pytest.raises(InvalidTemplates) as exc:
        await enqueue_run(
            db, initiative_id=initiative.id, label_types=["top"], regenerate_existing=False,
            requested_by=person.id, notify=False,
            template_overrides={"rail": str(template.id)})
    assert exc.value.problems == ["rail: not one of the run's label types"]


async def test_enqueue_run_rejects_override_wrong_template_type(db):
    from serversherpa.db.models import LabelTemplate

    initiative, person, assets, template = await _seed_initiative(db, n_assets=1)
    front_tpl = LabelTemplate(name=f"front-{uuid.uuid4()}", label_type="front", size_key="4x2",
                              dpi_key="203", language_key="zpl", kind="code", code="{asset_id}")
    db.add(front_tpl)
    await db.commit()
    with pytest.raises(InvalidTemplates) as exc:
        await enqueue_run(
            db, initiative_id=initiative.id, label_types=["top"], regenerate_existing=False,
            requested_by=person.id, notify=False,
            template_overrides={"top": str(front_tpl.id)})
    assert exc.value.problems == ["top: template is a 'front' template"]


async def test_enqueue_run_rejects_override_inactive_template(db):
    initiative, person, assets, template = await _seed_initiative(db, n_assets=1)
    template.is_active = False
    await db.commit()
    with pytest.raises(InvalidTemplates) as exc:
        await enqueue_run(
            db, initiative_id=initiative.id, label_types=["top"], regenerate_existing=False,
            requested_by=person.id, notify=False,
            template_overrides={"top": str(template.id)})
    assert exc.value.problems == [f"top: template {template.id} is not active"]


async def test_enqueue_run_rejects_override_unknown_template_id(db):
    initiative, person, assets, template = await _seed_initiative(db, n_assets=1)
    bogus = uuid.uuid4()
    with pytest.raises(InvalidTemplates) as exc:
        await enqueue_run(
            db, initiative_id=initiative.id, label_types=["top"], regenerate_existing=False,
            requested_by=person.id, notify=False,
            template_overrides={"top": str(bogus)})
    assert exc.value.problems == [f"top: template {bogus} is not active"]


async def test_enqueue_run_accumulates_multiple_override_problems(db):
    initiative, person, assets, template = await _seed_initiative(db, n_assets=1)
    with pytest.raises(InvalidTemplates) as exc:
        await enqueue_run(
            db, initiative_id=initiative.id, label_types=["top"], regenerate_existing=False,
            requested_by=person.id, notify=False,
            template_overrides={"top": str(uuid.uuid4()), "rail": str(uuid.uuid4())})
    assert len(exc.value.problems) == 2
    assert any("rail" in p and "not one of" in p for p in exc.value.problems)
    assert any(p.startswith("top: template") for p in exc.value.problems)


async def test_enqueue_run_no_overrides_defaults_to_empty_dict(db):
    initiative, person, *_ = await _seed_initiative(db, n_assets=1)
    run = await enqueue_run(db, initiative_id=initiative.id, label_types=["top"],
                            regenerate_existing=False, requested_by=person.id, notify=False)
    assert run.template_overrides == {}


# ── runner honors template_overrides ─────────────────────────────────

async def test_runner_override_wins_over_auto_match(db):
    """A destination-site auto-match exists, but the override points at
    a DIFFERENT active template of the same type — the override wins."""
    initiative, person, assets, auto_template = await _seed_initiative(db, n_assets=2)
    override_template = LabelTemplate(
        name=f"override-top-{uuid.uuid4()}", label_type="top", size_key="4x2", dpi_key="203",
        language_key="zpl", kind="code", code="OVERRIDE-{asset_id}",
        # Older than the seeded template so it can never BE the auto-match
        # (select_template orders version desc, updated_at desc) — otherwise
        # this test could pass with the override branch deleted.
        updated_at=datetime(2020, 1, 1, tzinfo=UTC))
    db.add(override_template)
    await db.commit()
    from serversherpa.labels.generate.select import select_template
    auto = await select_template(db, "top", initiative.destination_site_id, "203")
    assert auto is not None and auto.id == auto_template.id and auto.id != override_template.id

    run = _queued_run(initiative.id, person.id, label_types=["top"])
    run.template_overrides = {"top": str(override_template.id)}
    db.add(run)
    await db.commit()

    status = await process_run(db, run, sessionmaker=get_sessionmaker())
    assert status == "completed"
    await db.refresh(run)
    assert run.generated == 2 and run.errors == 0

    rows = (await db.execute(select(GeneratedLabel).where(
        GeneratedLabel.label_type == "top"))).scalars().all()
    assert len(rows) == 2
    assert all(r.template_id == override_template.id for r in rows)
    assert sorted(r.code for r in rows) == ["OVERRIDE-9000", "OVERRIDE-9001"]


async def test_runner_falls_back_to_no_template_when_override_deactivated(db):
    """The override was valid at enqueue time but the template was
    deactivated before the worker processed the run — the type is
    treated like it has no template at all (no_template:{type} errors),
    NOT silently reverted to the auto-match."""
    initiative, person, assets, auto_template = await _seed_initiative(db, n_assets=2)
    override_template = LabelTemplate(
        name=f"deactivated-top-{uuid.uuid4()}", label_type="top", size_key="4x2", dpi_key="203",
        language_key="zpl", kind="code", code="X-{asset_id}")
    db.add(override_template)
    await db.commit()

    run = _queued_run(initiative.id, person.id, label_types=["top"])
    run.template_overrides = {"top": str(override_template.id)}
    db.add(run)
    await db.commit()

    override_template.is_active = False
    await db.commit()

    status = await process_run(db, run, sessionmaker=get_sessionmaker())
    assert status == "completed"
    await db.refresh(run)
    assert run.generated == 0 and run.errors == 2
    assert run.error_summary.get("no_template:top") == 2

    rows = (await db.execute(select(GeneratedLabel).where(
        GeneratedLabel.label_type == "top"))).scalars().all()
    assert rows == []                       # not silently generated with the auto-match


# ── migration / head ──────────────────────────────────────────────

async def test_single_alembic_head_and_0056_in_history():
    """One head only (a competing migration would show two), and the
    label-run override migration is part of the chain. Not pinned to a
    specific head number — every later migration would otherwise have
    to edit this test."""
    import subprocess
    from pathlib import Path

    api_dir = Path(__file__).resolve().parents[1]
    heads = subprocess.run([str(api_dir / ".venv/bin/alembic"), "heads"], cwd=api_dir,
                           capture_output=True, text=True, check=True).stdout
    assert len(heads.strip().splitlines()) == 1, heads
    history = subprocess.run([str(api_dir / ".venv/bin/alembic"), "history"], cwd=api_dir,
                             capture_output=True, text=True, check=True).stdout
    assert "-> 0056" in history


async def test_migration_0055_schema_and_unique_indexes(db):
    initiative, person, assets, template = await _seed_initiative(db, n_assets=1)
    # capture plain values BEFORE any rollback below expires these ORM
    # objects — touching an expired attribute outside an awaited SQLAlchemy
    # call raises MissingGreenlet, so nothing past this point reads them.
    assert template.generation_rules == {}
    initiative_id, person_id = initiative.id, person.id
    asset_id, template_id, template_version = assets[0].id, template.id, template.version

    run = LabelGenerationRun(initiative_id=initiative_id, label_types=["top"],
                             requested_by=person_id, status="queued")
    db.add(run)
    await db.commit()
    assert run.template_overrides == {}          # migration 0056's column default

    dup = LabelGenerationRun(initiative_id=initiative_id, label_types=["front"],
                             requested_by=person_id, status="queued")
    db.add(dup)
    with pytest.raises(IntegrityError):
        await db.commit()
    await db.rollback()

    label = GeneratedLabel(entity_type="asset", entity_id=asset_id, initiative_id=None,
                           label_type="top", template_id=template_id,
                           template_version=template_version, language_key="zpl",
                           dpi_key="203", size_key="4x2", code="x", values={})
    db.add(label)
    await db.commit()
    dup_label = GeneratedLabel(entity_type="asset", entity_id=asset_id, initiative_id=None,
                               label_type="top", template_id=template_id,
                               template_version=template_version, language_key="zpl",
                               dpi_key="203", size_key="4x2", code="y", values={})
    db.add(dup_label)
    with pytest.raises(IntegrityError):
        await db.commit()
    await db.rollback()


async def test_runner_upsert_survives_postgres_generic_plan_switch(db, monkeypatch):
    """Regression: the ON CONFLICT target for generated_labels includes
    `coalesce(initiative_id, <nil uuid>)`. When that nil uuid was a bound
    parameter, Postgres matched the unique index only while asyncpg's
    prepared statement used custom plans — after five executions it switches
    to a generic plan, the parameter no longer folds to the index constant,
    and EVERY label from the sixth on failed with "no unique or exclusion
    constraint matching the ON CONFLICT specification". Eight assets in one
    session, each a batch (and so a statement) of its own, crosses that
    threshold; the sentinel must render inline."""
    monkeypatch.setattr(runner_module, "BATCH_SIZE", 1)
    initiative, person, assets, template = await _seed_initiative(db, n_assets=8)
    run = _queued_run(initiative.id, person.id, label_types=["top"])
    db.add(run)
    await db.commit()

    status = await process_run(db, run, sessionmaker=get_sessionmaker())

    assert status == "completed"
    await db.refresh(run)
    assert run.generated == 8 and run.errors == 0, run.error_summary
    rows = (await db.execute(select(GeneratedLabel).where(
        GeneratedLabel.initiative_id == initiative.id))).scalars().all()
    assert len(rows) == 8


# ── containers: one roster per entity kind ───────────────────────────

def test_entity_for_type_maps_container_types_and_defaults_to_asset():
    assert entity_for_type("container") == "container"
    assert entity_for_type("container_info") == "container"
    assert entity_for_type("top") == "asset"
    assert entity_for_type("something_new") == "asset"


async def test_a_container_type_walks_containers_not_assets(db):
    """The whole point of phase two: a container label type must produce one
    label per CONTAINER, stamped entity_type='container'."""
    initiative, person, _assets, _tpl = await _seed_initiative(db, n_assets=3)
    await _add_containers(db, initiative, ["crate-17", "crate-18"])
    await _seed_template(db, label_type="container")

    run = _queued_run(initiative.id, person.id, label_types=["container"])
    db.add(run)
    await db.commit()
    await process_run(db, run, sessionmaker=get_sessionmaker())

    await db.refresh(run)
    rows = (await db.execute(select(GeneratedLabel).where(
        GeneratedLabel.initiative_id == initiative.id,
        GeneratedLabel.label_type == "container"))).scalars().all()
    assert len(rows) == 2
    assert {r.entity_type for r in rows} == {"container"}
    assert sorted(r.code for r in rows) == ["crate-17", "crate-18"]
    assert run.generated == 2 and run.errors == 0


async def test_archived_containers_are_not_labeled(db):
    initiative, person, _assets, _tpl = await _seed_initiative(db, n_assets=0)
    await _add_containers(db, initiative, ["live-crate"])
    await _add_containers(db, initiative, ["old-crate"], archived=True)
    await _seed_template(db, label_type="container")

    run = _queued_run(initiative.id, person.id, label_types=["container"])
    db.add(run)
    await db.commit()
    await process_run(db, run, sessionmaker=get_sessionmaker())

    await db.refresh(run)
    assert run.generated == 1 and run.total == 1


async def test_a_mixed_run_totals_each_type_against_its_own_roster(db):
    """total used to be len(roster) * len(label_types); with two entity
    kinds the rosters differ in length and that arithmetic is wrong."""
    initiative, person, _assets, _top = await _seed_initiative(db, n_assets=3)
    await _add_containers(db, initiative, ["crate-17", "crate-18"])
    await _seed_template(db, label_type="container")

    run = _queued_run(initiative.id, person.id, label_types=["top", "container"])
    db.add(run)
    await db.commit()
    await process_run(db, run, sessionmaker=get_sessionmaker())

    await db.refresh(run)
    assert run.total == 5          # 3 assets + 2 containers, not 2 * 2 or 3 * 2
    assert run.generated == 5 and run.processed == 5


async def test_container_and_asset_labels_do_not_collide_on_upsert(db):
    """generated_labels is keyed on (entity_type, entity_id, initiative,
    label_type); a container and an asset must never overwrite each other."""
    initiative, person, _assets, _top = await _seed_initiative(db, n_assets=1)
    await _add_containers(db, initiative, ["crate-17"])
    await _seed_template(db, label_type="container")

    run = _queued_run(initiative.id, person.id, label_types=["top", "container"])
    db.add(run)
    await db.commit()
    await process_run(db, run, sessionmaker=get_sessionmaker())

    rows = (await db.execute(select(GeneratedLabel).where(
        GeneratedLabel.initiative_id == initiative.id))).scalars().all()
    assert len(rows) == 2
    assert {(r.entity_type, r.label_type) for r in rows} == {
        ("asset", "top"), ("container", "container")}


async def test_rerunning_a_container_type_skips_unchanged_labels(db):
    initiative, person, _assets, _tpl = await _seed_initiative(db, n_assets=0)
    await _add_containers(db, initiative, ["crate-17"])
    await _seed_template(db, label_type="container")

    first = _queued_run(initiative.id, person.id, label_types=["container"])
    db.add(first)
    await db.commit()
    await process_run(db, first, sessionmaker=get_sessionmaker())
    await db.refresh(first)
    assert first.generated == 1

    second = _queued_run(initiative.id, person.id, label_types=["container"])
    db.add(second)
    await db.commit()
    await process_run(db, second, sessionmaker=get_sessionmaker())
    await db.refresh(second)
    assert second.skipped == 1 and second.generated == 0


# ── generated labels per DPI (label builder, spec §4.1) ──────────────

def _builder_design(field):
    return {"schema": 2, "size": {"w": 4, "h": 2}, "elements": [
        {"id": "f1", "type": "field", "field": field, "x": 0.1, "y": 0.1, "w": 3.5,
         "h": 0.3, "rotation": 0, "display": "text",
         "font": {"family": "roboto", "weight": "regular"}, "sizePt": 18,
         "baselineIn": 0.2, "align": "left"},
    ]}


async def _builder_tree(db, *, label_type="top", field="asset_id"):
    """A global, active builder template and its 203/300/600 children."""
    from serversherpa.labels import templates_tree
    parent = await templates_tree.create_parent(
        db, name=f"Builder {label_type} {uuid.uuid4().hex[:6]}", description="",
        label_type=label_type, size_key="4x2", language_key="zpl",
        design=_builder_design(field), samples={}, site_ids=[], actor_id=None)
    await db.commit()
    children = await templates_tree.children_of(db, parent, include_old=False)
    return parent, {c.dpi_key: c.id for c in children}


async def _labels_by_dpi(db, label_type="top"):
    rows = (await db.execute(select(GeneratedLabel).where(
        GeneratedLabel.label_type == label_type))).scalars().all()
    out: dict[str, list[GeneratedLabel]] = {}
    for row in rows:
        out.setdefault(row.dpi_key, []).append(row)
    return out


async def test_runs_generate_per_dpi_and_keep_other_dpis(db):
    """A run renders the builder template's child at the run's DPI from the
    label builder's field values, and labels are keyed per DPI: a 300 run
    leaves the 203 labels alone, and a rerun at 203 skips its own current
    labels."""
    initiative, person, _assets, _ = await _seed_initiative(db, n_assets=2, top_template=False)
    _parent, children = await _builder_tree(db)

    first = _queued_run(initiative.id, person.id, dpi_key="203")
    db.add(first)
    await db.commit()
    assert await process_run(db, first, sessionmaker=get_sessionmaker()) == "completed"
    await db.refresh(first)
    assert (first.generated, first.errors, first.error_summary) == (2, 0, {})

    second = _queued_run(initiative.id, person.id, dpi_key="300")
    db.add(second)
    await db.commit()
    assert await process_run(db, second, sessionmaker=get_sessionmaker()) == "completed"
    await db.refresh(second)
    assert (second.generated, second.skipped, second.errors) == (2, 0, 0)

    by_dpi = await _labels_by_dpi(db)
    assert sorted(by_dpi) == ["203", "300"]
    for dpi, width in (("203", 812), ("300", 1200)):
        rows = by_dpi[dpi]
        assert len(rows) == 2
        assert {r.template_id for r in rows} == {children[dpi]}
        assert all(f"^PW{width}" in r.code for r in rows)
        assert sorted(r.values["asset_id"] for r in rows) == ["9000", "9001"]
        assert all("^FD9000^FS" in r.code or "^FD9001^FS" in r.code for r in rows)

    rerun = _queued_run(initiative.id, person.id, dpi_key="203")
    db.add(rerun)
    await db.commit()
    assert await process_run(db, rerun, sessionmaker=get_sessionmaker()) == "completed"
    await db.refresh(rerun)
    assert (rerun.generated, rerun.skipped) == (0, 2)
    assert {dpi: len(rows) for dpi, rows in (await _labels_by_dpi(db)).items()} == {
        "203": 2, "300": 2}


async def test_a_run_at_a_dpi_with_no_template_has_no_template(db):
    """The older single rows print at their own DPI only: a 300 run never
    falls back to a 203 template."""
    initiative, person, *_ = await _seed_initiative(db, n_assets=2)
    run = _queued_run(initiative.id, person.id, dpi_key="300")
    db.add(run)
    await db.commit()
    assert await process_run(db, run, sessionmaker=get_sessionmaker()) == "completed"
    await db.refresh(run)
    assert (run.generated, run.errors) == (0, 2)
    assert run.error_summary == {"no_template:top": 2}


async def test_a_builder_container_template_prints_the_container_fields(db):
    initiative, person, *_ = await _seed_initiative(db, n_assets=1, top_template=False)
    await _add_containers(db, initiative, ["ATL1-W1M-DC-02"])
    _parent, children = await _builder_tree(db, label_type="container", field="container_name")
    run = _queued_run(initiative.id, person.id, label_types=["container"], dpi_key="600")
    db.add(run)
    await db.commit()
    assert await process_run(db, run, sessionmaker=get_sessionmaker()) == "completed"
    await db.refresh(run)
    assert (run.generated, run.errors) == (1, 0)
    [label] = (await _labels_by_dpi(db, "container"))["600"]
    assert label.template_id == children["600"]
    assert "ATL1-W1M-DC-02" in label.code and "^PW2400" in label.code


async def test_enqueue_run_stores_the_dpi_and_rejects_an_unknown_one(db):
    from serversherpa.labels.generate import InvalidDpi
    initiative, person, *_ = await _seed_initiative(db, n_assets=1)
    run = await enqueue_run(db, initiative_id=initiative.id, label_types=["top"],
                            regenerate_existing=False, requested_by=person.id, notify=False)
    assert run.dpi_key == "300"
    run.status = "completed"
    await db.commit()
    run = await enqueue_run(db, initiative_id=initiative.id, label_types=["top"],
                            regenerate_existing=False, requested_by=person.id, notify=False,
                            dpi_key="203")
    assert run.dpi_key == "203"
    run.status = "completed"
    await db.commit()
    with pytest.raises(InvalidDpi):
        await enqueue_run(db, initiative_id=initiative.id, label_types=["top"],
                          regenerate_existing=False, requested_by=person.id, notify=False,
                          dpi_key="150")


async def test_enqueue_run_rejects_a_parent_or_another_dpi_as_an_override(db):
    """An override must print at the run's DPI: a builder parent never
    prints, and a child or row at another DPI would land in that DPI's
    labels."""
    initiative, person, _assets, legacy_203 = await _seed_initiative(db, n_assets=1)
    parent, children = await _builder_tree(db)
    with pytest.raises(InvalidTemplates) as exc:
        await enqueue_run(
            db, initiative_id=initiative.id, label_types=["top"], regenerate_existing=False,
            requested_by=person.id, notify=False, dpi_key="300",
            template_overrides={"top": str(parent.id)})
    assert exc.value.problems == ["top: pick one of the template's DPI versions"]
    for template_id in (children["203"], legacy_203.id):
        with pytest.raises(InvalidTemplates) as exc:
            await enqueue_run(
                db, initiative_id=initiative.id, label_types=["top"],
                regenerate_existing=False, requested_by=person.id, notify=False,
                dpi_key="300", template_overrides={"top": str(template_id)})
        assert exc.value.problems == ["top: template prints at 203 DPI, not 300"]
    run = await enqueue_run(
        db, initiative_id=initiative.id, label_types=["top"], regenerate_existing=False,
        requested_by=person.id, notify=False, dpi_key="300",
        template_overrides={"top": str(children["300"])})
    assert run.template_overrides == {"top": str(children["300"])}
