"""labels/generate/refresh.py: new labels for assets whose source or
destination location was updated. The queue the edits fill
(queue_location_refresh), the refresh that empties it (refresh_once), and
its place in the label worker's loop and in `label-worker --once`.

Spec: docs/superpowers/specs/2026-12-23-auto-generate-labels-design.md"""

import asyncio
import contextlib
import logging
import time
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import DBAPIError
from typer.testing import CliRunner

from serversherpa import cli
from serversherpa.db.engine import get_sessionmaker
from serversherpa.db.models import (
    Asset,
    GeneratedLabel,
    InitiativeAsset,
    LabelGenerationRun,
    LabelRefresh,
    LabelTemplate,
    LabelVocab,
    SystemConfig,
)
from serversherpa.labels.generate import jobs, worker
from serversherpa.labels.generate import refresh as refresh_module
from serversherpa.labels.generate import runner as runner_module
from serversherpa.labels.generate.refresh import (
    LOCATION_FIELDS,
    location_of,
    queue_location_refresh,
    refresh_once,
)
from serversherpa.labels.generate.runner import process_run
from serversherpa.labels.generate.select import select_template
from serversherpa.labels.generate.staleness import out_of_date_ids
from tests.test_label_generate_runner import (
    _queued_run,
    _seed_initiative,
    kill_connection,
    label_inserts,
)


async def _switch(db, on=True):
    """conftest's clean_db resets system_config before every test."""
    await db.merge(SystemConfig(
        section="labels", data={"auto_generate_on_location_update": on}))
    await db.commit()


async def _queued(db) -> int:
    return await db.scalar(select(func.count()).select_from(LabelRefresh))


async def _until(check, *, seconds=10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        await asyncio.sleep(0.02)
    return False


# ── what counts as a location update ─────────────────────────────────

def _row(**changes):
    fields = dict(source_pod="P1", source_rack="NAP7 R1", source_ru=Decimal("12"),
                  source_position="front", destination_pod="P2", destination_rack="NAP11 R1",
                  destination_ru=Decimal("20"), destination_position="rear")
    return InitiativeAsset(**{**fields, **changes})


def test_location_of_ignores_equal_numbers():
    assert LOCATION_FIELDS == (
        "source_pod", "source_rack", "source_ru", "source_position",
        "destination_pod", "destination_rack", "destination_ru", "destination_position")
    assert location_of(_row()) == ("P1", "NAP7 R1", 12, "front", "P2", "NAP11 R1", 20, "rear")
    assert location_of(_row(source_ru=Decimal("12.0"))) == location_of(_row())


@pytest.mark.parametrize("field", LOCATION_FIELDS)
def test_location_of_sees_every_field(field):
    changed = Decimal("33") if field.endswith("_ru") else "elsewhere"
    assert location_of(_row(**{field: changed})) != location_of(_row())
    assert location_of(_row(**{field: None})) != location_of(_row())


def test_location_of_ignores_other_fields():
    assert location_of(_row(priority_wave="2", cable_info="x")) == location_of(_row())


# ── queue_location_refresh ───────────────────────────────────────────

async def test_switch_off_queues_nothing(db):
    initiative, _, assets, _ = await _seed_initiative(db, n_assets=1)
    assert await queue_location_refresh(db, initiative.id, [assets[0].id]) == 0  # no row: off
    await _switch(db, on=False)
    assert await queue_location_refresh(db, initiative.id, [assets[0].id]) == 0
    await db.commit()
    assert await _queued(db) == 0


async def test_switch_on_queues_each_asset_once(db):
    initiative, _, (a, b), _ = await _seed_initiative(db, n_assets=2)
    await _switch(db)
    assert await queue_location_refresh(db, initiative.id, [a.id, a.id, b.id]) == 2
    async with get_sessionmaker()() as other:
        assert await _queued(other) == 0                 # the caller has not committed
    await db.commit()
    async with get_sessionmaker()() as other:
        rows = (await other.execute(select(
            LabelRefresh.initiative_id, LabelRefresh.asset_id))).all()
    assert sorted(map(tuple, rows)) == sorted([(initiative.id, a.id), (initiative.id, b.id)])


async def test_nothing_to_queue(db):
    initiative, *_ = await _seed_initiative(db, n_assets=1)
    await _switch(db)
    assert await queue_location_refresh(db, initiative.id, []) == 0
    await db.commit()
    assert await _queued(db) == 0


async def test_an_asset_added_in_the_same_transaction_can_be_queued(db):
    """An import adds the asset, its initiative row and the queue row at once."""
    initiative, *_ = await _seed_initiative(db, n_assets=1)
    await _switch(db)
    asset = Asset(id=uuid.uuid4(), legacy_id=77, name="new")
    db.add(asset)
    assert await queue_location_refresh(db, initiative.id, [asset.id]) == 1
    await db.commit()
    assert await db.scalar(select(LabelRefresh.asset_id)) == asset.id


async def test_a_rolled_back_edit_queues_nothing(db):
    initiative, _, (asset,), _ = await _seed_initiative(db, n_assets=1)
    initiative_id, asset_id = initiative.id, asset.id
    await _switch(db)
    assert await queue_location_refresh(db, initiative_id, {asset_id}) == 1
    await db.rollback()
    assert await _queued(db) == 0


# ── refresh_once ─────────────────────────────────────────────────────

DESTINATION = "{asset_id}|{destination_raw}"
NOWHERE = dict.fromkeys(LOCATION_FIELDS)
LOGGER = "serversherpa.labels.generate.refresh"


async def _template(db, label_type="top", *, dpi_key="203", code=DESTINATION, **fields):
    """An active template for every site: the automatic choice for its type
    and DPI, unless another one has a higher version."""
    template = LabelTemplate(
        name=f"{label_type}-{dpi_key}-{uuid.uuid4()}", label_type=label_type, size_key="4x2",
        dpi_key=dpi_key, language_key="zpl", kind="code", code=code, **fields)
    db.add(template)
    await db.commit()
    return template


async def _move(db, **kwargs):
    """A move whose Top template (203 DPI) prints the destination, with the
    setting on: (initiative, person, assets, template)."""
    initiative, person, assets, template = await _seed_initiative(db, **kwargs)
    if template is not None:
        template.code = DESTINATION
    if await db.get(SystemConfig, "labels") is None:
        await _switch(db)
    await db.commit()
    return initiative, person, assets, template


async def _generate(db, initiative, person, *, label_type="top", dpi_key="203", template=None):
    run = _queued_run(initiative.id, person.id, label_types=[label_type], dpi_key=dpi_key)
    if template is not None:                       # picked by hand on Generate Labels
        run.template_overrides = {label_type: str(template.id)}
    db.add(run)
    await db.commit()
    assert await process_run(db, run, sessionmaker=get_sessionmaker()) == "completed"
    assert run.errors == 0, run.error_summary


async def _relabel(db, asset, template, *, age):
    """As if a run with `template` had made the asset's label `age` ago."""
    await db.execute(update(GeneratedLabel).where(GeneratedLabel.entity_id == asset.id).values(
        template_id=template.id, generated_at=datetime.now(UTC) - age))
    await db.commit()


async def _relocate(initiative, asset, **location):
    """What an edit does: change the location and queue the asset, in one
    transaction."""
    async with get_sessionmaker()() as session:
        await session.execute(update(InitiativeAsset).where(
            InitiativeAsset.initiative_id == initiative.id,
            InitiativeAsset.asset_id == asset.id).values(**location))
        assert await queue_location_refresh(session, initiative.id, [asset.id]) == 1
        await session.commit()


async def _labels() -> dict[tuple, GeneratedLabel]:
    async with get_sessionmaker()() as reader:
        return {(row.entity_id, row.label_type, row.dpi_key): row
                for row in await reader.scalars(select(GeneratedLabel))}


async def _codes(asset) -> dict[tuple[str, str], str]:
    return {(label_type, dpi_key): label.code
            for (entity_id, label_type, dpi_key), label in (await _labels()).items()
            if entity_id == asset.id}


def _warnings(caplog):
    return [r for r in caplog.records if r.name == LOGGER and r.levelno >= logging.WARNING]


async def test_an_empty_queue_is_no_work(db):
    assert await refresh_once(get_sessionmaker()) is False


async def test_refresh_replaces_only_the_moved_assets_label(db):
    initiative, person, assets, template = await _move(db, n_assets=3)
    await _generate(db, initiative, person)
    before = await _labels()
    await _relocate(initiative, assets[1], destination_rack="NAP11 R99")

    assert await refresh_once(get_sessionmaker()) is True

    after = await _labels()
    assert after.keys() == before.keys()
    moved = after.pop((assets[1].id, "top", "203"))
    assert (moved.code, moved.run_id, moved.template_id) == ("9001|NAP11 R99", None, template.id)
    assert {key: label.generated_at for key, label in after.items()} == {
        key: before[key].generated_at for key in after}
    async with get_sessionmaker()() as reader:
        labels = (await reader.scalars(select(GeneratedLabel))).all()
        assert await out_of_date_ids(reader, labels) == set()
    assert await _queued(db) == 0
    assert await refresh_once(get_sessionmaker()) is False


async def test_refresh_covers_every_type_and_dpi_in_use(db):
    initiative, person, (asset, _), _ = await _move(db, n_assets=2)
    await _template(db, "rail", dpi_key="300")
    await _template(db, "front", dpi_key="300")                # not in use: stays that way
    await _generate(db, initiative, person)
    await _generate(db, initiative, person, label_type="rail", dpi_key="300")
    await _relocate(initiative, asset, destination_rack="NAP11 R99")

    assert await refresh_once(get_sessionmaker()) is True
    assert await _codes(asset) == {("top", "203"): "9000|NAP11 R99",
                                   ("rail", "300"): "9000|NAP11 R99"}


async def test_first_labels_are_top_and_front_at_300(db):
    initiative, _, (asset, _), _ = await _move(db, n_assets=2)     # its Top prints at 203
    for label_type in ("top", "front", "rail"):
        await _template(db, label_type, dpi_key="300")
    await _relocate(initiative, asset, destination_rack="NAP11 R99")

    assert await refresh_once(get_sessionmaker()) is True
    labels = await _labels()
    assert {key: label.code for key, label in labels.items()} == {
        (asset.id, "top", "300"): "9000|NAP11 R99",
        (asset.id, "front", "300"): "9000|NAP11 R99"}
    assert all(label.run_id is None for label in labels.values())
    assert await _queued(db) == 0


@pytest.mark.parametrize(("templates", "front_on", "made"), [
    (["top"], True, {("top", "300")}),
    ([], True, set()),
    (["top", "front"], False, {("top", "300")}),
])
async def test_first_labels_skip_a_type_without_a_template_or_switched_off(
        db, caplog, templates, front_on, made):
    initiative, _, (asset,), _ = await _move(db, n_assets=1)
    for label_type in templates:
        await _template(db, label_type, dpi_key="300")
    (await db.get(LabelVocab, ("type", "front"))).is_active = front_on
    await db.commit()
    await _relocate(initiative, asset, destination_rack="NAP11 R99")

    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert await refresh_once(get_sessionmaker()) is True
    assert set(await _codes(asset)) == made
    assert await _queued(db) == 0
    assert _warnings(caplog) == []


async def test_asset_without_a_label_gets_the_types_in_use(db):
    """From the template of the initiative's newest label, here one picked by
    hand that the automatic choice would not use."""
    initiative, person, (asset, older, newest), picked = await _move(db, n_assets=3)
    automatic = await _template(db, version=5, code="automatic {asset_id}")
    for label_type in ("top", "front"):
        await _template(db, label_type, dpi_key="300")
    await _generate(db, initiative, person)
    await _relabel(db, older, automatic, age=timedelta(hours=2))
    await _relabel(db, newest, picked, age=timedelta(hours=1))
    await db.execute(delete(GeneratedLabel).where(GeneratedLabel.entity_id == asset.id))
    await db.commit()
    await _relocate(initiative, asset, destination_rack="NAP11 R99")

    assert await refresh_once(get_sessionmaker()) is True
    assert await _codes(asset) == {("top", "203"): "9000|NAP11 R99"}


@pytest.mark.parametrize("siblings_have_labels", [True, False])
async def test_empty_location_makes_no_first_label(db, siblings_have_labels):
    initiative, person, (asset, _), _ = await _move(db, n_assets=2)
    await _template(db, "top", dpi_key="300")
    if siblings_have_labels:
        await _generate(db, initiative, person)
        await db.execute(delete(GeneratedLabel).where(GeneratedLabel.entity_id == asset.id))
        await db.commit()
    await _relocate(initiative, asset, **NOWHERE)
    assert await refresh_once(get_sessionmaker()) is True
    assert await _codes(asset) == {}
    assert await _queued(db) == 0


@pytest.mark.parametrize("field", LOCATION_FIELDS)
async def test_any_part_of_a_location_is_enough_for_a_first_label(db, field):
    initiative, _, (asset,), _ = await _move(db, n_assets=1)
    await _template(db, "top", dpi_key="300", code="{asset_id}")
    value = Decimal("0") if field.endswith("_ru") else "A"
    await _relocate(initiative, asset, **{**NOWHERE, field: value})
    assert await refresh_once(get_sessionmaker()) is True
    assert await _codes(asset) == {("top", "300"): "9000"}


async def test_a_cleared_location_replaces_the_label(db):
    initiative, person, (asset,), _ = await _move(db, n_assets=1)
    await _generate(db, initiative, person)
    await _relocate(initiative, asset, **NOWHERE)
    assert await refresh_once(get_sessionmaker()) is True
    assert await _codes(asset) == {("top", "203"): "9000|"}


async def test_keeps_the_hand_picked_template(db):
    """Not the automatic choice, nor what the initiative's newest label uses."""
    initiative, person, (asset, sibling), picked = await _move(db, n_assets=2)
    automatic = await _template(db, version=5, code="automatic {asset_id}")
    assert (await select_template(
        db, "top", initiative.destination_site_id, "203")).id == automatic.id
    await _generate(db, initiative, person, template=picked)
    newer = await _template(db, code="newer {asset_id}")
    await _relabel(db, asset, picked, age=timedelta(hours=2))
    await _relabel(db, sibling, newer, age=timedelta(hours=1))
    await _relocate(initiative, asset, destination_rack="NAP11 R99")

    assert await refresh_once(get_sessionmaker()) is True
    label = (await _labels())[(asset.id, "top", "203")]
    assert (label.template_id, label.code) == (picked.id, "9000|NAP11 R99")


@pytest.mark.parametrize("change", [{"is_active": False}, {"dpi_key": "300"}])
async def test_switched_off_template_falls_back_to_the_automatic_choice(db, change):
    initiative, person, (asset,), picked = await _move(db, n_assets=1)
    automatic = await _template(db, version=5, code="automatic {destination_raw}")
    await _generate(db, initiative, person, template=picked)
    await db.execute(update(LabelTemplate).where(LabelTemplate.id == picked.id).values(**change))
    await db.commit()
    await _relocate(initiative, asset, destination_rack="NAP11 R99")

    assert await refresh_once(get_sessionmaker()) is True
    label = (await _labels())[(asset.id, "top", "203")]
    assert (label.template_id, label.code) == (automatic.id, "automatic NAP11 R99")


async def test_no_usable_template_keeps_the_old_label(db, caplog):
    initiative, person, (asset, _), template = await _move(db, n_assets=2)
    await _generate(db, initiative, person)
    template.is_active = False
    await db.commit()
    await _relocate(initiative, asset, destination_rack="NAP11 R99")

    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert await refresh_once(get_sessionmaker()) is True
    assert await _codes(asset) == {("top", "203"): "9000|NAP11 R0"}
    assert await _queued(db) == 0
    assert ["no active top template at 203 DPI" in r.getMessage()
            for r in _warnings(caplog)] == [True]


async def test_unchanged_text_is_skipped(db):
    initiative, person, (asset,), template = await _move(db, n_assets=1)
    template.code = "{asset_id}|{source_raw}"
    await db.commit()
    await _generate(db, initiative, person)
    before = (await _labels())[(asset.id, "top", "203")]
    await _relocate(initiative, asset, destination_rack="NAP11 R99")

    assert await refresh_once(get_sessionmaker()) is True
    after = (await _labels())[(asset.id, "top", "203")]
    assert (after.generated_at, after.run_id) == (before.generated_at, before.run_id)
    assert await _queued(db) == 0


async def test_asset_no_longer_on_the_initiative(db, caplog):
    initiative, person, (asset, _), _ = await _move(db, n_assets=2)
    await _generate(db, initiative, person)
    await _relocate(initiative, asset, destination_rack="NAP11 R99")
    await db.execute(delete(InitiativeAsset).where(InitiativeAsset.asset_id == asset.id))
    await db.commit()

    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert await refresh_once(get_sessionmaker()) is True
    assert await _codes(asset) == {("top", "203"): "9000|NAP11 R0"}
    assert await _queued(db) == 0
    assert _warnings(caplog) == []


async def test_waits_for_a_running_run(db):
    initiative, person, (asset,), _ = await _move(db, n_assets=1)
    await _generate(db, initiative, person)
    other, _, (other_asset,), _ = await _move(
        db, n_assets=1, top_template=False, model_name="other", legacy_base=9500)
    await _template(db, "top", dpi_key="300")
    run = _queued_run(initiative.id, person.id)                  # status 'running'
    db.add(run)
    await db.commit()
    await _relocate(initiative, asset, destination_rack="NAP11 R99")

    assert await refresh_once(get_sessionmaker()) is False
    assert await _queued(db) == 1
    assert await _codes(asset) == {("top", "203"): "9000|NAP11 R0"}

    # only that initiative waits
    await _relocate(other, other_asset, destination_rack="NAP11 R50")
    assert await refresh_once(get_sessionmaker()) is True
    assert await _codes(other_asset) == {("top", "300"): "9500|NAP11 R50"}
    assert await _queued(db) == 1

    run.status = "completed"
    await db.commit()
    assert await refresh_once(get_sessionmaker()) is True
    assert await _codes(asset) == {("top", "203"): "9000|NAP11 R99"}


async def test_refresh_writes_in_one_statement(db, caplog):
    initiative, person, assets, _ = await _move(db, n_assets=25)
    await _generate(db, initiative, person)
    for asset in assets:
        await _relocate(initiative, asset, destination_rack="NAP11 R99")
    with label_inserts() as inserts, caplog.at_level(logging.INFO, logger=LOGGER):
        assert await refresh_once(get_sessionmaker()) is True
    assert len(inserts) == 1
    assert "25 asset(s): 25 generated, 0 skipped, 0 errors" in caplog.text
    assert {label.code for label in (await _labels()).values()} == {
        f"{asset.legacy_id}|NAP11 R99" for asset in assets}
    assert await _queued(db) == 0


async def test_row_added_during_a_refresh_is_kept(db, monkeypatch):
    """A second edit while the worker is on the first: it does not wait for
    the worker, and its own row is there for the next pass."""
    initiative, person, (asset,), _ = await _move(db, n_assets=1)
    await _generate(db, initiative, person)
    await _relocate(initiative, asset, destination_rack="NAP11 R99")
    real = refresh_module._write_pending

    async def edit_then_write(*args, **kwargs):
        await asyncio.wait_for(
            _relocate(initiative, asset, destination_rack="NAP11 R55"), timeout=10)
        return await real(*args, **kwargs)

    monkeypatch.setattr(refresh_module, "_write_pending", edit_then_write)
    assert await refresh_once(get_sessionmaker()) is True
    monkeypatch.undo()
    assert await _codes(asset) == {("top", "203"): "9000|NAP11 R99"}  # what was read first
    assert await _queued(db) == 1

    assert await refresh_once(get_sessionmaker()) is True
    assert await _codes(asset) == {("top", "203"): "9000|NAP11 R55"}
    assert await _queued(db) == 0


async def test_leaves_rows_another_worker_has(db):
    initiative, person, (a, b), _ = await _move(db, n_assets=2)
    await _generate(db, initiative, person)
    await _relocate(initiative, a, destination_rack="NAP11 R98")
    await _relocate(initiative, b, destination_rack="NAP11 R99")
    async with get_sessionmaker()() as other_worker:
        await other_worker.execute(select(LabelRefresh.id).where(
            LabelRefresh.asset_id == a.id).with_for_update())
        assert await asyncio.wait_for(refresh_once(get_sessionmaker()), timeout=10) is True
        assert await asyncio.wait_for(refresh_once(get_sessionmaker()), timeout=10) is False
    assert await _codes(a) == {("top", "203"): "9000|NAP11 R0"}
    assert await _codes(b) == {("top", "203"): "9001|NAP11 R99"}
    assert (await db.scalars(select(LabelRefresh.asset_id))).all() == [a.id]


async def test_two_workers_never_leave_the_older_location(db, monkeypatch):
    """Two-slot environments have two label workers on one database. Worker A
    has read the old location when an edit queues the asset again; worker B
    must leave that row, or A would write the old label over B's new one."""
    initiative, person, (asset,), _ = await _move(db, n_assets=1)
    await _generate(db, initiative, person)
    await _relocate(initiative, asset, destination_rack="NAP11 OLD")
    real, worker_b = refresh_module._write_pending, []

    async def edit_and_worker_b_first(*args, **kwargs):
        monkeypatch.setattr(refresh_module, "_write_pending", real)      # worker A only
        await _relocate(initiative, asset, destination_rack="NAP11 NEW")
        worker_b.append(await refresh_once(get_sessionmaker()))
        return await real(*args, **kwargs)

    monkeypatch.setattr(refresh_module, "_write_pending", edit_and_worker_b_first)
    assert await refresh_once(get_sessionmaker()) is True                # worker A
    while await refresh_once(get_sessionmaker()):
        pass
    assert await _codes(asset) == {("top", "203"): "9000|NAP11 NEW"}
    assert worker_b == [False]


async def test_a_run_waits_for_the_refresh_in_progress(db, monkeypatch, caplog):
    """A run another worker claims while its initiative is being refreshed.
    The two write the same labels in another order, so side by side they
    would deadlock and one of them would lose labels to it."""
    initiative, person, assets, _ = await _move(db, n_assets=2)
    await _template(db, "front")
    for label_type in ("top", "front"):
        await _generate(db, initiative, person, label_type=label_type)
    for asset in assets:
        await _relocate(initiative, asset, destination_rack="NAP11 R99")
    run = _queued_run(initiative.id, person.id, label_types=["top", "front"],
                      regenerate_existing=True)
    run.status = "queued"
    db.add(run)
    await db.commit()
    real, tasks, order = refresh_module._write_pending, [], []

    async def the_labels_lock_is_waited_for() -> bool:       # not a label row's
        async with get_sessionmaker()() as session:
            return bool(await session.scalar(text(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                "AND wait_event_type = 'Lock' AND wait_event = 'advisory'")))

    async def claim_the_run_halfway(session, pending, **kwargs):
        order.extend(label.fields["label_type"] for label in pending)
        if order[-1] == "top":                 # both fronts are written, no top yet
            tasks.append(asyncio.create_task(worker.run_once(get_sessionmaker())))
            while not (tasks[0].done() or await the_labels_lock_is_waited_for()):
                await asyncio.sleep(0.02)
        return await real(session, pending, **kwargs)

    monkeypatch.setattr(refresh_module, "_write_pending", claim_the_run_halfway)
    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert await asyncio.wait_for(refresh_once(get_sessionmaker()), timeout=30) is True
    assert await asyncio.wait_for(tasks[0], timeout=30) is True
    assert order == ["front", "front", "top", "top"]
    assert "2 asset(s): 4 generated, 0 skipped, 0 errors" in caplog.text

    async with get_sessionmaker()() as fresh:
        row = await fresh.get(LabelGenerationRun, run.id)
        assert (row.status, row.generated, row.errors, row.error_summary) == (
            "completed", 4, 0, {})
    for asset in assets:
        assert await _codes(asset) == dict.fromkeys(
            [("top", "203"), ("front", "203")], f"{asset.legacy_id}|NAP11 R99")
    labels = (await _labels()).values()
    assert {label.run_id for label in labels} == {run.id}           # the run was last


async def test_leaves_an_initiative_that_is_locked(db):
    initiative, person, (asset,), _ = await _move(db, n_assets=1)
    await _generate(db, initiative, person)
    await _relocate(initiative, asset, destination_rack="NAP11 R99")
    async with get_sessionmaker()() as other_worker:
        assert await jobs.try_lock_labels(other_worker, initiative.id) is True
        assert await asyncio.wait_for(refresh_once(get_sessionmaker()), timeout=10) is False
        assert await _queued(db) == 1
        assert await _codes(asset) == {("top", "203"): "9000|NAP11 R0"}
        # another initiative's lock is another lock
        async with get_sessionmaker()() as third:
            assert await jobs.try_lock_labels(third, uuid.uuid4()) is True
    assert await refresh_once(get_sessionmaker()) is True          # its transaction ended
    assert await _codes(asset) == {("top", "203"): "9000|NAP11 R99"}


async def test_takes_one_batch_oldest_first(db, monkeypatch):
    monkeypatch.setattr(refresh_module, "BATCH_SIZE", 2)
    initiative, person, assets, _ = await _move(db, n_assets=3)
    await _generate(db, initiative, person)
    for asset in reversed(assets):
        await _relocate(initiative, asset, destination_rack="NAP11 R99")
    assert await refresh_once(get_sessionmaker()) is True
    assert (await db.scalars(select(LabelRefresh.asset_id))).all() == [assets[0].id]
    assert await refresh_once(get_sessionmaker()) is True
    assert await _queued(db) == 0


async def test_switching_it_off_drops_what_is_waiting(db, caplog):
    """The queue can be long when it happens: a large import, or a worker
    that was paused. Off means no label is made any more."""
    initiative, person, (labeled, unlabeled), _ = await _move(db, n_assets=2)
    await _generate(db, initiative, person)
    await db.execute(delete(GeneratedLabel).where(GeneratedLabel.entity_id == unlabeled.id))
    await db.commit()
    before = await _labels()
    for asset in (labeled, unlabeled):
        await _relocate(initiative, asset, destination_rack="NAP11 R99")
    await _switch(db, on=False)

    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert await refresh_once(get_sessionmaker()) is True
    (label,) = (await _labels()).values()
    assert (label.code, label.generated_at) == (
        "9000|NAP11 R0", before[(labeled.id, "top", "203")].generated_at)
    assert await _queued(db) == 0
    (line,) = [r for r in caplog.records if r.name == LOGGER]
    assert line.levelno == logging.INFO and "2 queued" in line.getMessage()
    assert await refresh_once(get_sessionmaker()) is False


async def test_switching_it_off_halfway_drops_every_batch_left(db, monkeypatch):
    monkeypatch.setattr(refresh_module, "BATCH_SIZE", 2)
    initiative, person, assets, _ = await _move(db, n_assets=7)
    await _generate(db, initiative, person)
    for asset in assets:
        await _relocate(initiative, asset, destination_rack="NAP11 R99")
    assert await refresh_once(get_sessionmaker()) is True
    await _switch(db, on=False)

    left = [await _queued(db)]
    while await refresh_once(get_sessionmaker()):
        left.append(await _queued(db))
    assert left == [5, 3, 1, 0]
    assert [(await _codes(asset))[("top", "203")] for asset in assets] == [
        "9000|NAP11 R99", "9001|NAP11 R99", *(f"900{i}|NAP11 R{i}" for i in range(2, 7))]


async def test_switched_off_drops_only_the_rows_it_took(db):
    """Those of an initiative with a run going wait for the run, as always."""
    busy, person, (busy_asset,), _ = await _move(db, n_assets=1)
    idle, _, (idle_asset,), _ = await _move(
        db, n_assets=1, top_template=False, model_name="other", legacy_base=9500)
    await _template(db, "top", dpi_key="300")                    # a first label could be made
    run = _queued_run(busy.id, person.id)                        # status 'running'
    db.add(run)
    await db.commit()
    await _relocate(busy, busy_asset, destination_rack="NAP11 R99")
    await _relocate(idle, idle_asset, destination_rack="NAP11 R99")
    await _switch(db, on=False)

    assert await refresh_once(get_sessionmaker()) is True
    assert (await db.scalars(select(LabelRefresh.asset_id))).all() == [busy_asset.id]
    assert await refresh_once(get_sessionmaker()) is False

    run.status = "completed"
    await db.commit()
    assert await refresh_once(get_sessionmaker()) is True
    assert await _queued(db) == 0
    assert await _labels() == {}


@pytest.mark.parametrize("failure", ["render", "database"])
async def test_one_broken_asset_does_not_stop_the_rest(db, monkeypatch, caplog, failure):
    initiative, person, assets, _ = await _move(db, n_assets=3)
    await _generate(db, initiative, person)
    for asset in assets:
        await _relocate(initiative, asset, destination_rack="NAP11 R99")
    real = runner_module.render_label

    def broken(template, values, **kwargs):
        if values["asset_id"] != "9001":
            return real(template, values, **kwargs)
        if failure == "render":
            raise ValueError("boom")
        return None, set()                    # code is NOT NULL: the upsert itself fails

    monkeypatch.setattr(runner_module, "render_label", broken)
    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert await refresh_once(get_sessionmaker()) is True
    assert [(await _codes(asset))[("top", "203")] for asset in assets] == [
        "9000|NAP11 R99", "9001|NAP11 R1", "9002|NAP11 R99"]
    assert await _queued(db) == 0
    (warning,) = _warnings(caplog)
    assert "1 label(s) could not be generated" in warning.getMessage()
    assert "SN-1" in warning.getMessage()
    assert "3 asset(s): 2 generated, 0 skipped, 1 errors" in caplog.text


@pytest.fixture(params=["code", "database"])
async def one_of_two_fails(db, monkeypatch, request):
    """Two moves with a queued asset each; the one queued first fails to
    refresh: (its asset, the other's asset)."""
    bad, person, (bad_asset,), _ = await _move(db, n_assets=1)
    good, _, (good_asset,), _ = await _move(
        db, n_assets=1, top_template=False, model_name="other", legacy_base=9500)
    for initiative in (bad, good):
        await _generate(db, initiative, person)
    await _relocate(bad, bad_asset, destination_rack="NAP11 R99")
    await _relocate(good, good_asset, destination_rack="NAP11 R99")
    real, bad_id = refresh_module.load_roster, bad.id

    async def broken(session, initiative_id, *args):
        if initiative_id == bad_id:
            if request.param == "database":            # an error, not a lost connection
                await session.execute(text("SELECT 1/0"))
            raise RuntimeError("boom")
        return await real(session, initiative_id, *args)

    monkeypatch.setattr(refresh_module, "load_roster", broken)
    return bad_asset, good_asset


async def test_a_failing_initiative_is_dropped_and_others_go_on(db, one_of_two_fails, caplog):
    bad_asset, good_asset = one_of_two_fails
    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert await refresh_once(get_sessionmaker()) is True
    assert await _codes(bad_asset) == {("top", "203"): "9000|NAP11 R0"}
    assert await _codes(good_asset) == {("top", "203"): "9500|NAP11 R99"}
    assert await _queued(db) == 0                      # and it is not tried forever
    (error,) = _warnings(caplog)
    assert error.exc_info is not None and "label refresh failed" in error.getMessage()


async def test_the_rows_stay_when_the_database_is_down(db, one_of_two_fails, monkeypatch):
    async def down(session, taken):
        raise OSError("connection refused")

    monkeypatch.setattr(refresh_module, "_finish", down)
    with pytest.raises(OSError, match="connection refused"):
        await refresh_once(get_sessionmaker())
    assert await _queued(db) == 2


@pytest.mark.parametrize(("module", "step"), [
    (refresh_module, "_take"),               # before the rows are ours
    (refresh_module, "load_roster"),
    (runner_module, "_upsert_labels"),       # where one asset's own error is only counted
    (refresh_module, "_finish"),
])
async def test_a_lost_connection_keeps_the_rows(db, monkeypatch, module, step):
    """A Postgres restart during a refresh costs nothing: the next pass makes
    the labels."""
    initiative, person, assets, _ = await _move(db, n_assets=2)
    await _generate(db, initiative, person)
    for asset in assets:
        await _relocate(initiative, asset, destination_rack="NAP11 R99")
    real = getattr(module, step)

    async def lose_the_connection(session, *args, **kwargs):
        monkeypatch.setattr(module, step, real)               # this once
        await kill_connection(session)
        return await real(session, *args, **kwargs)

    monkeypatch.setattr(module, step, lose_the_connection)
    with pytest.raises(DBAPIError) as lost:
        await refresh_once(get_sessionmaker())
    assert lost.value.connection_invalidated
    assert await _queued(db) == 2
    assert [await _codes(asset) for asset in assets] == [
        {("top", "203"): "9000|NAP11 R0"}, {("top", "203"): "9001|NAP11 R1"}]

    assert await refresh_once(get_sessionmaker()) is True
    assert [await _codes(asset) for asset in assets] == [
        {("top", "203"): "9000|NAP11 R99"}, {("top", "203"): "9001|NAP11 R99"}]
    assert await _queued(db) == 0


# ── the worker loop ──────────────────────────────────────────────────

@pytest.fixture
def loop_calls(monkeypatch):
    """What each pass of the loop called, in order; the test sets what a
    refresh and a run answer (a value, or an exception to raise)."""
    monkeypatch.setattr("serversherpa.system.db_logging.install", lambda name: None)
    calls: list[str] = []
    answers: dict = {"refresh": False, "run": False}

    def fake(name):
        async def call(maker) -> bool:
            calls.append(name)
            await asyncio.sleep(0)
            if isinstance(answers[name], Exception):
                raise answers[name]
            return answers[name]
        return call

    monkeypatch.setattr(worker, "refresh_once", fake("refresh"))
    monkeypatch.setattr(worker, "run_once", fake("run"))
    return calls, answers


@contextlib.asynccontextmanager
async def _loop(poll_seconds):
    task = asyncio.create_task(worker.run_forever(poll_seconds=poll_seconds))
    try:
        yield
        assert not task.done(), "the worker stopped"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_the_loop_refreshes_then_runs_and_sleeps_when_both_are_idle(db, loop_calls):
    calls, _ = loop_calls
    async with _loop(poll_seconds=30):
        assert await _until(lambda: len(calls) >= 2)
        await asyncio.sleep(0.3)
    assert calls == ["refresh", "run"]


@pytest.mark.parametrize("busy", ["refresh", "run"])
async def test_the_loop_does_not_sleep_while_either_has_work(db, loop_calls, busy):
    calls, answers = loop_calls
    answers[busy] = True
    async with _loop(poll_seconds=30):
        assert await _until(lambda: len(calls) >= 6)
    assert calls[:6] == ["refresh", "run"] * 3


@pytest.mark.parametrize(("broken", "message"), [
    ("refresh", "label refresh queue"), ("run", "could not poll the label queue")])
async def test_one_failing_never_blocks_the_other(db, loop_calls, caplog, broken, message):
    calls, answers = loop_calls
    answers[broken] = OSError("connection refused")
    with caplog.at_level(logging.WARNING, logger="serversherpa.labels.generate.worker"):
        async with _loop(poll_seconds=0.02):
            assert await _until(
                lambda: calls.count("refresh") >= 3 and calls.count("run") >= 3)
    # one line per outage, not one per pass
    assert len([r for r in caplog.records if message in r.getMessage()]) == 1


async def test_a_paused_worker_does_neither(db, loop_calls, monkeypatch):
    calls, _ = loop_calls
    polls = {"n": 0}

    async def paused(maker, state) -> bool:
        polls["n"] += 1
        return True

    monkeypatch.setattr("serversherpa.system.admin_config.poll_workers_paused", paused)
    async with _loop(poll_seconds=0.02):
        assert await _until(lambda: polls["n"] >= 3)
    assert calls == []


# ── label-worker --once ──────────────────────────────────────────────

async def test_run_once_path(db, monkeypatch):
    """The command's async body, run in the test's own loop (CliRunner would
    nest asyncio.run inside it): every refresh, then one run."""
    monkeypatch.setattr(refresh_module, "BATCH_SIZE", 1)
    initiative, person, assets, _ = await _move(db, n_assets=2)
    await _generate(db, initiative, person)
    for asset in assets:
        await _relocate(initiative, asset, destination_rack="NAP11 R99")
    run = _queued_run(initiative.id, person.id)
    run.status, run.started_at = "queued", None
    db.add(run)
    await db.commit()

    assert await cli._label_worker_once() is True
    assert await _queued(db) == 0
    async with get_sessionmaker()() as fresh:
        row = await fresh.get(LabelGenerationRun, run.id)
        assert (row.status, row.generated, row.skipped) == ("completed", 0, 2)
    assert [await _codes(asset) for asset in assets] == [
        {("top", "203"): "9000|NAP11 R99"}, {("top", "203"): "9001|NAP11 R99"}]
    assert await cli._label_worker_once() is False


@pytest.mark.parametrize(("worked", "message"), [
    (True, "processed 1 run"), (False, "queue empty")])
def test_once_keeps_its_two_messages(monkeypatch, worked, message):
    async def fake() -> bool:
        return worked

    async def no_dispose():
        pass

    monkeypatch.setattr(cli, "set_application_name", lambda name: None)
    monkeypatch.setattr(cli, "dispose_engine", no_dispose)
    monkeypatch.setattr(cli, "_label_worker_once", fake)
    result = CliRunner().invoke(cli.app, ["label-worker", "--once"])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == message
