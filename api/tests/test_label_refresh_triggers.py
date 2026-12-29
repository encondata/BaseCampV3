"""The two places an asset's location is edited, and what they put on the
label refresh queue: PATCH /initiatives/assets/{id}, and the From-To import
(imports/move_assets.py run_import, which the move setup wizard uses too).
What happens to the queue afterward is test_label_refresh.py.

Spec: docs/superpowers/specs/2026-12-23-auto-generate-labels-design.md"""

import uuid

import pytest
from sqlalchemy import select

from serversherpa.db.engine import get_sessionmaker
from serversherpa.db.models import Asset, InitiativeAsset, LabelRefresh
from serversherpa.imports import move_assets
from serversherpa.imports.move_assets import run_import
from serversherpa.labels.generate.refresh import LOCATION_FIELDS, refresh_once
from serversherpa.status_rules.engine import invalidate_cache
from tests.test_assets_api import login
from tests.test_initiative_status_scans_api import _attached
from tests.test_label_refresh import _generate, _switch
from tests.test_label_refresh import _move as _labeled_move
from tests.test_move_asset_import_commit import _move as _import_move
from tests.test_move_asset_import_commit import _row
from tests.test_status_rules_engine import _rule


@pytest.fixture(autouse=True)
def _fresh_rules():
    """A status edit runs the status rules, which are cached."""
    invalidate_cache()
    yield
    invalidate_cache()


async def _queue() -> list[tuple[uuid.UUID, uuid.UUID]]:
    """What is committed on the queue: an (initiative, asset) per row."""
    async with get_sessionmaker()() as reader:
        rows = await reader.execute(select(LabelRefresh.initiative_id, LabelRefresh.asset_id))
        return sorted(map(tuple, rows))


# ── the initiative's asset row, edited in the portal ─────────────────

async def _edit(client, headers, row_id, *, expect=200, **fields):
    resp = await client.patch(f"/initiatives/assets/{row_id}", headers=headers, json=fields)
    assert resp.status_code == expect, resp.text
    return resp.json()


@pytest.mark.parametrize("field", LOCATION_FIELDS)
async def test_edit_queues_the_asset(client, db, seeded_user, field):
    headers = await login(client)
    initiative_id, asset, row = await _attached(client, db, headers)
    await _switch(db)
    await _edit(client, headers, row["id"], **{field: 12 if field.endswith("_ru") else "B7"})
    assert await _queue() == [(uuid.UUID(initiative_id), asset.id)]


async def test_edit_with_the_switch_off_queues_nothing(client, db, seeded_user):
    headers = await login(client)
    _, _, row = await _attached(client, db, headers)
    edited = await _edit(client, headers, row["id"], destination_rack="B7")
    assert edited["destination_rack"] == "B7"
    assert await _queue() == []


@pytest.mark.parametrize("fields", [
    {"owner": "Ops"}, {"priority_wave": "2"}, {"source_verified": True}, {"status": "in_transit"},
], ids=lambda fields: next(iter(fields)))
async def test_other_fields_queue_nothing(client, db, seeded_user, fields):
    headers = await login(client)
    _, _, row = await _attached(client, db, headers)
    await _switch(db)
    edited = await _edit(client, headers, row["id"], **fields)
    assert {name: edited[name] for name in fields} == fields
    assert await _queue() == []


async def test_same_value_queues_nothing(client, db, seeded_user):
    headers = await login(client)
    _, _, row = await _attached(client, db, headers)
    await _edit(client, headers, row["id"], destination_ru=12)
    await _switch(db)
    await _edit(client, headers, row["id"], destination_ru=12, source_rack="")
    assert await _queue() == []


async def test_failed_rule_leaves_no_queue_row(client, db, seeded_user):
    headers = await login(client)
    _, _, row = await _attached(client, db, headers)
    await _switch(db)
    db.add(_rule("Broken", status="in_transit", actions=(
        ("set_asset_status", {"status": "no-such-status"}),)))
    await db.commit()
    error = await _edit(client, headers, row["id"], expect=409,
                        destination_rack="B7", status="in_transit")
    assert error["detail"]["code"] == "rule_failed"
    assert await _queue() == []


async def test_edit_to_new_label(client, db, seeded_user):
    """The whole way: a location edited in the portal, the label worker's
    pass, and the label Generate Labels lists afterward."""
    initiative, person, (asset, _), _ = await _labeled_move(db, n_assets=2)
    await _generate(db, initiative, person)
    row_id = await db.scalar(select(InitiativeAsset.id).where(
        InitiativeAsset.initiative_id == initiative.id, InitiativeAsset.asset_id == asset.id))
    headers = await login(client)

    async def label():
        resp = await client.get("/labels/generated", headers=headers, params={
            "initiative_id": str(initiative.id), "entity_id": str(asset.id)})
        assert resp.status_code == 200, resp.text
        [only] = resp.json()
        return only["code"], only["stale"]

    assert await label() == ("9000|NAP11 R0", False)
    await _edit(client, headers, row_id, destination_rack="NAP11 R99")
    assert await label() == ("9000|NAP11 R0", True)
    assert await refresh_once(get_sessionmaker()) is True
    assert await label() == ("9000|NAP11 R99", False)


# ── the From-To import ───────────────────────────────────────────────

async def _import(db, move, *rows, **options):
    """Import `rows`, each the row's columns, as the worker does."""
    options = {"write": True, **options}
    return await run_import(db, initiative_id=move.id, added_by=None, rows=[
        _row(number, **columns) for number, columns in enumerate(rows, 2)], **options)


async def _queued_serials(move) -> list[str]:
    async with get_sessionmaker()() as reader:
        return sorted(await reader.scalars(
            select(Asset.serial_number).join(LabelRefresh, LabelRefresh.asset_id == Asset.id)
            .where(LabelRefresh.initiative_id == move.id)))


def _to(serial, rack, **columns):
    return {"serial_number": serial, "destination_rack": rack, "destination_ru": "12", **columns}


async def test_reimport_queues_only_the_moved_rows(db):
    move = await _import_move(db)
    await _import(db, move, _to("SN-1", "B1"), _to("SN-2", "B2"), _to("SN-3", "B3"))
    await _switch(db)                          # does not go back over the first import
    result = await _import(db, move, _to("SN-1", "B1", owner="Ops"), _to("SN-2", "B9"),
                           _to("SN-3", "B3"))
    assert (result["summary"]["updated"], result["summary"]["unchanged"]) == (2, 1)
    assert await _queued_serials(move) == ["sn-2"]


async def test_first_import_queues_the_rows_with_a_location(db):
    move = await _import_move(db)
    await _switch(db)
    result = await _import(db, move, _to("SN-1", "B1"), {"serial_number": "SN-2", "owner": "Ops"},
                           {"serial_number": "SN-3", "source_ru": "0"})
    assert result["summary"]["created"] == 3
    assert await _queued_serials(move) == ["sn-1", "sn-3"]


async def test_import_with_the_switch_off_queues_nothing(db):
    move = await _import_move(db)
    await _import(db, move, _to("SN-1", "B1"))
    await _import(db, move, _to("SN-1", "B9"))
    assert await _queue() == []


async def test_import_check_queues_nothing(db):
    move = await _import_move(db)
    await _import(db, move, _to("SN-1", "B1"))
    await _switch(db)
    result = await _import(db, move, _to("SN-1", "B9"), _to("SN-2", "B2"), write=False)
    assert (result["summary"]["updated"], result["summary"]["created"]) == (1, 1)
    await db.commit()
    assert await _queue() == []


async def test_uncommitted_import_queues_in_the_same_transaction(db):
    """The move setup wizard creates the move and its assets in one
    transaction of its own."""
    move = await _import_move(db)
    await _switch(db)
    move_id = move.id
    await _import(db, move, _to("SN-1", "B1"), _to("SN-2", "B2"), commit=False)
    in_transaction = await db.scalars(
        select(LabelRefresh.asset_id).where(LabelRefresh.initiative_id == move_id))
    assert len(in_transaction.all()) == 2
    assert await _queue() == []
    await db.rollback()
    assert (await db.scalars(select(LabelRefresh))).all() == []


@pytest.mark.parametrize("cancel, queued", [
    (False, ["sn-1", "sn-2", "sn-3"]), (True, ["sn-1", "sn-2"])], ids=["whole", "canceled"])
async def test_each_batch_queues_its_own_rows(db, monkeypatch, cancel, queued):
    monkeypatch.setattr(move_assets, "BATCH_SIZE", 2)
    move = await _import_move(db)
    await _switch(db)
    after_first_batch = []

    async def is_cancelled():                  # asked once the batch is committed
        after_first_batch.extend(await _queued_serials(move))
        return cancel

    result = await _import(db, move, _to("SN-1", "B1"), _to("SN-2", "B2"), _to("SN-3", "B3"),
                           is_cancelled=is_cancelled)
    assert result["cancelled"] is cancel
    assert after_first_batch == ["sn-1", "sn-2"]
    assert await _queued_serials(move) == queued


async def test_a_serial_twice_in_the_file_is_queued_once(db):
    move = await _import_move(db)
    await _switch(db)
    await _import(db, move, _to("SN-1", "B1"), _to("SN-1", "B2"))
    assert await _queued_serials(move) == ["sn-1"]
