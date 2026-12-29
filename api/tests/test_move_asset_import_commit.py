"""Commit pass: per-row writes, RFID, collisions, audit, batching, cancel."""

import json
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from serversherpa.db.models import (
    Asset, AssetModel, AssetModelAlias, AuditLog, Initiative,
    InitiativeAsset,
)
from serversherpa.imports import move_assets
from serversherpa.imports.move_assets import (
    parse_row, run_import,
)
from serversherpa.imports.parsing import CANONICAL


async def _move(db):
    ini = Initiative(name="Move C", initiative_type="move", status="planned")
    db.add(ini)
    await db.flush()
    return ini


def _row(n, **over):
    canonical = {c: "" for c in CANONICAL}
    canonical.update(over)
    return parse_row(n, canonical, dict(over), generate_serials=False)


async def test_commit_creates_models_assets_and_roster(db):
    ini = await _move(db)
    model = AssetModel(make="Dell", model="R740", ru_size=2)
    db.add(model)
    await db.commit()

    rows = [
        _row(2, serial_number="SN-1", asset_make="Dell", asset_model="R740",
             priority="Wave 1", source_rack="A1", source_ru="10",
             source_position="Front",
             destination_rack="B1", destination_ru="20",
             destination_position="Rear", data_1="sw1",
             vendor_involvement="y"),
        _row(3, serial_number="SN-2", asset_make="Ghost", asset_model="GX-1"),
    ]
    result = await run_import(db, initiative_id=ini.id, added_by=None,
                              rows=rows, make_model_mode="hybrid",
                              write=True, source_label="test-file.csv")
    assert result["summary"]["created"] == 2
    assert result["summary"]["models_created"] == 1
    assert result["summary"]["collisions_flagged"] == 0

    a1 = await db.scalar(select(Asset).where(Asset.serial_number == "sn-1"))
    assert a1.model_id == model.id
    assert a1.source == "import"
    ghost = await db.scalar(select(AssetModel).where(
        AssetModel.make == "Ghost"))
    assert ghost is not None and "FORCED" in ghost.knowledge

    assoc = await db.scalar(select(InitiativeAsset).where(
        InitiativeAsset.asset_id == a1.id))
    assert assoc.priority_wave == "Wave 1"
    assert assoc.source_ru == Decimal("10")
    assert assoc.source_position == "Front"
    assert assoc.destination_position == "Rear"
    assert assoc.status == "loaded_in_system"
    assert assoc.vendor_involved is True
    assert json.loads(assoc.cable_info) == {"data_1": "sw1"}
    assert assoc.raw_ft["serial_number"] == "SN-1"

    # ONE summary audit row, not one per asset
    audits = (await db.scalars(select(AuditLog).where(
        AuditLog.action == "asset_import"))).all()
    assert len(audits) == 1
    assert audits[0].changes["created"] == 2
    assert audits[0].changes["source"] == "test-file.csv"


async def test_reimport_updates_and_keeps_status(db):
    ini = await _move(db)
    rows = [_row(2, serial_number="SN-R", destination_rack="B1",
                 destination_ru="5")]
    await run_import(db, initiative_id=ini.id, added_by=None, rows=rows,
                     write=True)
    assoc = await db.scalar(select(InitiativeAsset).where(
        InitiativeAsset.initiative_id == ini.id))
    assoc.status = "complete"
    assoc.destination_rack = "OLD"
    await db.commit()

    result = await run_import(db, initiative_id=ini.id, added_by=None,
                              rows=rows, write=True)
    assert result["summary"] == {
        "total_rows": 1, "processed_rows": 1, "created": 0, "updated": 1,
        "unchanged": 0, "review": 0, "errors": 0, "collisions_flagged": 0,
        "orphans_flagged": 0, "client_id": None, "moved": 0, "skipped": 0}
    await db.refresh(assoc)
    assert assoc.status == "complete"               # an updated list never resets it
    assert assoc.destination_rack == "B1"
    # no duplicate asset or roster row
    assert await db.scalar(select(func.count()).select_from(Asset)) == 1
    assert await db.scalar(
        select(func.count()).select_from(InitiativeAsset)) == 1


async def test_per_row_semantics_bad_rows_do_not_block(db):
    ini = await _move(db)
    rows = [
        _row(2, serial_number="SN-OK"),
        _row(3),                                            # error row
        _row(4, serial_number="SN-REV", asset_make="Nope",
             asset_model="NX"),                             # review (fuzzy)
    ]
    result = await run_import(db, initiative_id=ini.id, added_by=None,
                              rows=rows, write=True)
    assert result["summary"]["created"] == 1
    assert result["summary"]["errors"] == 1
    assert result["summary"]["review"] == 1
    assert await db.scalar(
        select(func.count()).select_from(InitiativeAsset)) == 1


async def test_rfid_written_and_conflicts_skipped(db):
    ini = await _move(db)
    holder = Asset(serial_number="sn-holder", rfid_tag="TAG1".rjust(24, "0"))
    bare = Asset(serial_number="sn-bare")
    db.add_all([holder, bare])
    await db.commit()
    rows = [
        _row(2, serial_number="SN-NEW", rfid_tag="TAG1"),    # conflict: skip
        _row(3, serial_number="SN-BARE", rfid_tag="TAG9"),   # existing asset: write
    ]
    await run_import(db, initiative_id=ini.id, added_by=None, rows=rows,
                     write=True)
    created = await db.scalar(select(Asset).where(
        Asset.serial_number == "sn-new"))
    assert created.rfid_tag is None
    await db.refresh(bare)
    assert bare.rfid_tag == "TAG9".rjust(24, "0")


async def test_rfid_saved_in_house_format(db):
    """Tags are stored as the kiosk stores them: whitespace out, upper-cased,
    left-padded with zeros to 24 characters."""
    ini = await _move(db)
    existing = Asset(serial_number="sn-old")
    db.add(existing)
    await db.commit()
    rows = [
        _row(2, serial_number="SN-SHORT", rfid_tag="100568"),
        _row(3, serial_number="SN-OLD", rfid_tag=" e2 80 ab "),
    ]
    await run_import(db, initiative_id=ini.id, added_by=None, rows=rows,
                     write=True)
    created = await db.scalar(select(Asset).where(
        Asset.serial_number == "sn-short"))
    assert created.rfid_tag == "000000000000000000100568"
    await db.refresh(existing)
    assert existing.rfid_tag == "000000000000000000E280AB"


async def test_rfid_conflict_ignores_stored_padding(db):
    """A tag stored unpadded on another asset is the same physical tag as
    its padded form, so the row's tag is skipped, not written twice."""
    ini = await _move(db)
    holder = Asset(serial_number="sn-holder", rfid_tag="100568")
    db.add(holder)
    await db.commit()
    rows = [_row(2, serial_number="SN-NEW", rfid_tag="000000000000000000100568")]
    result = await run_import(db, initiative_id=ini.id, added_by=None,
                              rows=rows, write=True)
    created = await db.scalar(select(Asset).where(
        Asset.serial_number == "sn-new"))
    assert created.rfid_tag is None
    [d] = result["details"]
    assert "skipped" in d["message"] and "sn-holder" in d["message"]


async def test_rfid_own_unpadded_tag_is_repadded(db):
    """The row's own asset holding the tag unpadded is not a conflict:
    the import re-saves it in the 24-character format."""
    ini = await _move(db)
    own = Asset(serial_number="sn-own", rfid_tag="100568")
    db.add(own)
    await db.commit()
    rows = [_row(2, serial_number="SN-OWN", rfid_tag="100568")]
    result = await run_import(db, initiative_id=ini.id, added_by=None,
                              rows=rows, write=True)
    await db.refresh(own)
    assert own.rfid_tag == "000000000000000000100568"
    [d] = result["details"]
    assert "skipped" not in d["message"]


@pytest.mark.parametrize("bad", ["TAG-1", "1" * 25])
async def test_invalid_rfid_skipped_with_note(db, bad):
    """A tag that can't be stored in the house format (not letters and
    digits, or over 24 characters) is skipped; the row still imports."""
    ini = await _move(db)
    rows = [_row(2, serial_number="SN-BAD", rfid_tag=bad)]
    result = await run_import(db, initiative_id=ini.id, added_by=None,
                              rows=rows, write=True)
    created = await db.scalar(select(Asset).where(
        Asset.serial_number == "sn-bad"))
    assert created is not None and created.rfid_tag is None
    [d] = result["details"]
    assert d["status"] == "created"
    assert bad in d["message"] and "skipped" in d["message"]


async def test_collision_detection_flags_overlaps(db):
    ini = await _move(db)
    model = AssetModel(make="Big", model="4U", ru_size=4)
    db.add(model)
    await db.commit()
    rows = [
        _row(2, serial_number="SN-A", asset_make="Big", asset_model="4U",
             destination_rack="R1", destination_ru="10"),    # RUs 10-13
        _row(3, serial_number="SN-B",
             destination_rack="R1", destination_ru="12"),    # RU 12 (size 1)
        _row(4, serial_number="SN-C",
             destination_rack="R1", destination_ru="30"),    # clear
        _row(5, serial_number="SN-D",
             destination_rack="R2", destination_ru="12"),    # other rack
    ]
    result = await run_import(db, initiative_id=ini.id, added_by=None,
                              rows=rows, write=True)
    assert result["summary"]["collisions_flagged"] == 2
    assert result["summary"]["orphans_flagged"] == 0
    statuses = dict((await db.execute(
        select(Asset.serial_number, InitiativeAsset.status)
        .join(InitiativeAsset, InitiativeAsset.asset_id == Asset.id))).all())
    assert statuses["sn-a"] == "location_collision"
    assert statuses["sn-b"] == "location_collision"
    assert statuses["sn-c"] == "loaded_in_system"
    assert statuses["sn-d"] == "loaded_in_system"


async def test_nodes_inside_a_chassis_are_not_collisions(db):
    """The example initiative's shape: a chassis at an integer RU with
    nodes at .1 to .4 under it. Neither model carries an ru_size, exactly
    as the import force-creates them."""
    ini = await _move(db)
    rows = [_row(2, serial_number="CH-33", asset_make="Dell",
                 asset_model="Isilon H5600",
                 destination_rack="R1", destination_ru="33")]
    rows += [_row(2 + i, serial_number=f"ND-33-{i}", asset_make="Dell",
                  asset_model="H5600 node",
                  destination_rack="R1", destination_ru=f"33.{i}")
             for i in (1, 2, 3, 4)]
    result = await run_import(db, initiative_id=ini.id, added_by=None,
                              rows=rows, make_model_mode="force", write=True)
    assert result["summary"]["collisions_flagged"] == 0
    assert result["summary"]["orphans_flagged"] == 0
    statuses = set(await db.scalars(select(InitiativeAsset.status)))
    assert statuses == {"loaded_in_system"}


async def test_node_without_a_chassis_is_flagged_orphan(db):
    ini = await _move(db)
    rows = [_row(2, serial_number="ND-1", destination_rack="R1",
                 destination_ru="20.1"),
            _row(3, serial_number="SRV-1", destination_rack="R1",
                 destination_ru="30")]
    result = await run_import(db, initiative_id=ini.id, added_by=None,
                              rows=rows, write=True)
    assert result["summary"]["collisions_flagged"] == 0
    assert result["summary"]["orphans_flagged"] == 1
    statuses = dict((await db.execute(
        select(Asset.serial_number, InitiativeAsset.status)
        .join(InitiativeAsset, InitiativeAsset.asset_id == Asset.id))).all())
    assert statuses["nd-1"] == "orphan_node"
    assert statuses["srv-1"] == "loaded_in_system"


async def test_batching_progress_and_cancel(db, monkeypatch):
    monkeypatch.setattr(move_assets, "BATCH_SIZE", 2)
    ini = await _move(db)
    rows = [_row(n, serial_number=f"SN-{n}") for n in range(2, 8)]  # 6 rows
    seen = []

    async def progress(processed, created, updated, errors):
        seen.append(processed)

    async def cancel_after_first_batch() -> bool:
        return len(seen) >= 1

    result = await run_import(db, initiative_id=ini.id, added_by=None,
                              rows=rows, write=True, progress=progress,
                              is_cancelled=cancel_after_first_batch)
    assert result["cancelled"] is True
    assert result["summary"]["processed_rows"] == 2
    # first batch is durably committed
    assert await db.scalar(
        select(func.count()).select_from(InitiativeAsset)) == 2


async def test_batch_checkpoint_fires_when_boundary_is_error_row(db, monkeypatch):
    monkeypatch.setattr(move_assets, "BATCH_SIZE", 2)
    ini = await _move(db)
    canonical_err = {c: "" for c in CANONICAL}
    rows = [
        _row(2, serial_number="SN-1"),
        parse_row(3, canonical_err, {}, generate_serials=False),  # error row on the boundary
        _row(4, serial_number="SN-2"),
        _row(5, serial_number="SN-3"),
    ]
    seen = []

    async def progress(processed, created, updated, errors):
        seen.append((processed, errors))

    result = await run_import(db, initiative_id=ini.id, added_by=None,
                              rows=rows, write=True, progress=progress)
    # boundary at processed=2 lands on the error row — checkpoint must still fire
    assert (2, 1) in seen
    assert result["summary"]["created"] == 3


async def test_review_row_keeps_rfid_skip_note(db):
    ini = await _move(db)
    holder = Asset(serial_number="sn-holder", rfid_tag="TAGR".rjust(24, "0"))
    db.add(holder)
    await db.commit()
    # fuzzy mode + unmatched make/model -> review row; conflicting RFID -> note
    rows = [_row(2, serial_number="SN-REV", asset_make="Nope",
                 asset_model="NX", rfid_tag="TAGR")]
    result = await run_import(db, initiative_id=ini.id, added_by=None,
                              rows=rows, write=True)
    [d] = result["details"]
    assert d["status"] == "review"
    assert "not found" in d["message"]
    assert "TAGR" in d["message"] and "skipped" in d["message"]


async def test_pods_land_on_roster_and_source_pod_on_asset(db):
    ini = await _move(db)
    kept = Asset(serial_number="sn-kept", pod_number="3")
    moved = Asset(serial_number="sn-moved", pod_number="3")
    db.add_all([kept, moved])
    await db.commit()
    rows = [
        _row(2, serial_number="SN-NEW", source_pod="14", destination_pod="9"),
        _row(3, serial_number="SN-KEPT", destination_pod="9"),   # blank source keeps 3
        _row(4, serial_number="SN-MOVED", source_pod="14"),      # overwrites 3
    ]
    await run_import(db, initiative_id=ini.id, added_by=None, rows=rows,
                     write=True)
    new = await db.scalar(select(Asset).where(Asset.serial_number == "sn-new"))
    assert new.pod_number == "14"
    await db.refresh(kept)
    await db.refresh(moved)
    assert kept.pod_number == "3"
    assert moved.pod_number == "14"
    assoc = await db.scalar(select(InitiativeAsset).where(
        InitiativeAsset.asset_id == new.id))
    assert (assoc.source_pod, assoc.destination_pod) == ("14", "9")
    assoc_kept = await db.scalar(select(InitiativeAsset).where(
        InitiativeAsset.asset_id == kept.id))
    assert (assoc_kept.source_pod, assoc_kept.destination_pod) == (None, "9")


async def test_validate_mode_writes_no_pods(db):
    ini = await _move(db)
    bare = Asset(serial_number="sn-bare")
    db.add(bare)
    await db.commit()
    rows = [_row(2, serial_number="SN-BARE", source_pod="14")]
    result = await run_import(db, initiative_id=ini.id, added_by=None,
                              rows=rows, write=False)
    assert result["summary"]["created"] == 1
    await db.refresh(bare)
    assert bare.pod_number is None


async def test_commit_false_never_commits_and_rolls_back_cleanly(db, monkeypatch):
    """The move-setup worker owns the transaction: with commit=False the
    pipeline flushes but never commits — not per batch, not at the end."""
    from serversherpa.db.engine import get_sessionmaker

    monkeypatch.setattr(move_assets, "BATCH_SIZE", 2)
    ini = await _move(db)
    await db.commit()
    commits = 0
    real_commit = db.commit

    async def counting_commit():
        nonlocal commits
        commits += 1
        await real_commit()

    monkeypatch.setattr(db, "commit", counting_commit)
    seen = []

    async def progress(processed, created, updated, errors):
        seen.append(processed)

    rows = [_row(n, serial_number=f"SN-{n}") for n in range(2, 7)]      # 5 rows
    result = await run_import(db, initiative_id=ini.id, added_by=None, rows=rows,
                              write=True, progress=progress, commit=False)
    assert commits == 0
    assert result["summary"]["created"] == 5
    assert seen == [2, 4, 5]                      # batch boundaries, then the final call
    assert await db.scalar(select(func.count()).select_from(InitiativeAsset)) == 5
    await db.rollback()
    async with get_sessionmaker()() as other:
        assert await other.scalar(select(func.count()).select_from(Asset)) == 0


async def test_progress_every_overrides_the_batch_size(db):
    ini = await _move(db)
    seen = []

    async def progress(processed, created, updated, errors):
        seen.append(processed)

    rows = [_row(n, serial_number=f"SN-{n}") for n in range(2, 8)]      # 6 rows
    await run_import(db, initiative_id=ini.id, added_by=None, rows=rows, write=True,
                     progress=progress, commit=False, progress_every=2)
    assert seen == [2, 4, 6, 6]
