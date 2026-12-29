"""An updated From-To, imported over assets that are already on the move: it
keeps their statuses, leaves the columns it doesn't have alone, and records
what it changed (imports/ft_record.py)."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from serversherpa.db.engine import get_sessionmaker
from serversherpa.db.models import Asset, Client, ClientGroup, Initiative, InitiativeAsset
from serversherpa.imports.ft_record import is_flagged
from serversherpa.imports.move_assets import rows_from_file, run_import

LONG_AGO = datetime(2026, 1, 5, 9, 30, tzinfo=UTC)
FT_COLUMNS = ("ft_updated_at", "ft_location_changed", "ft_changes")
NO_RECORD = (None, False, None)


async def _move(db, **fields) -> Initiative:
    move = Initiative(name="Move U", initiative_type="move", status="in_progress", **fields)
    db.add(move)
    await db.commit()
    return move


def _sheet(*rows: dict) -> list[dict]:
    """The rows of a file whose columns are the keys of its rows, read as the
    worker reads them. A key a row leaves out is a blank cell in it."""
    columns = list(dict.fromkeys(column for row in rows for column in row))
    lines = [columns, *([row.get(column, "") for column in columns] for row in rows)]
    return rows_from_file("ft.csv", "\n".join(",".join(line) for line in lines).encode(), None)


async def _import(db, move, *rows, **options) -> dict:
    return await run_import(db, initiative_id=move.id, added_by=None, rows=_sheet(*rows),
                            **{"write": True, **options})


async def _stored(move) -> dict[str, tuple[InitiativeAsset, Asset]]:
    """{serial: (roster row, asset)} as a brand-new session reads them."""
    async with get_sessionmaker()() as reader:
        return {asset.serial_number: (row, asset) for row, asset in await reader.execute(
            select(InitiativeAsset, Asset).join(Asset, Asset.id == InitiativeAsset.asset_id)
            .where(InitiativeAsset.initiative_id == move.id))}


async def _one(move) -> tuple[InitiativeAsset, Asset]:
    [found] = (await _stored(move)).values()
    return found


async def _set(db, move, **fields) -> None:
    """Set columns on every roster row of the move, and date both the rows and
    their assets long ago, so anything written afterward shows."""
    for row, asset in await db.execute(
            select(InitiativeAsset, Asset).join(Asset, Asset.id == InitiativeAsset.asset_id)
            .where(InitiativeAsset.initiative_id == move.id)):
        for column, value in fields.items():
            setattr(row, column, value)
        row.updated_at = asset.updated_at = LONG_AGO
    await db.commit()
    db.expunge_all()                          # the next import reads them again


def _record(row) -> tuple:
    return tuple(getattr(row, column) for column in FT_COLUMNS)


def _said(result) -> list[tuple[str, str]]:
    return [(d["status"], d["message"]) for d in result["details"]]


def _srv(rack="B1", **columns) -> dict:
    return {"Serial Number": "SN-1", "Destination Rack": rack, **columns}


# ── status ───────────────────────────────────────────────────────────

async def test_a_progressed_asset_keeps_its_status(db):
    move, job = await _move(db), uuid.uuid4()
    await _import(db, move, _srv("B1"))
    scanned = LONG_AGO + timedelta(days=1)
    await _set(db, move, status="on_truck", status_at=scanned)

    start = datetime.now(UTC)
    result = await _import(db, move, _srv("B2"), job_id=job)

    assert _said(result) == [
        ("updated", "Asset updated in move. Destination Rack: B1 → B2")]
    row, _asset = await _one(move)
    assert (row.status, row.status_at) == ("on_truck", scanned)
    assert row.destination_rack == "B2"
    assert start <= row.ft_updated_at <= datetime.now(UTC)
    assert row.updated_at == row.ft_updated_at
    assert row.ft_location_changed is True
    assert row.ft_changes == {
        "job_id": str(job), "status": "on_truck",
        "fields": {"destination_rack": {"from": "B1", "to": "B2"}}}
    assert is_flagged(row.ft_changes)


async def test_a_new_row_starts_loaded_with_no_record(db):
    move = await _move(db)
    result = await _import(db, move, _srv("B1", **{"Vendor Involvement": ""}),
                           job_id=uuid.uuid4())
    assert _said(result) == [("created", "Asset added to move")]
    row, _asset = await _one(move)
    assert (row.status, row.status_at) == ("loaded_in_system", None)
    assert row.vendor_involved is False
    assert _record(row) == NO_RECORD


async def test_placement_still_restates_loaded_rows(db):
    move = await _move(db)
    two = [{"Serial Number": serial, "Destination Rack": "B1", "Destination RU": "10"}
           for serial in ("SN-1", "SN-2")]
    await _import(db, move, *two)
    assert {row.status for row, _ in (await _stored(move)).values()} == {"location_collision"}

    await _import(db, move, two[0], {**two[1], "Destination RU": "20"})
    rows = await _stored(move)
    assert {row.status for row, _ in rows.values()} == {"loaded_in_system"}
    assert rows["sn-2"][0].ft_changes["status"] == "location_collision"
    assert not is_flagged(rows["sn-2"][0].ft_changes)


async def test_the_placement_check_sees_a_status_a_scan_set_during_the_import(db):
    """The importer read the row before the scan; what it read is not what
    the placement check may go by."""
    move = await _move(db)
    two = [{"Serial Number": serial, "Destination Rack": "B1", "Destination RU": "10"}
           for serial in ("SN-1", "SN-2")]
    await _import(db, move, *two)
    [row] = [row for serial, (row, _) in (await _stored(move)).items() if serial == "sn-2"]
    db.expunge_all()

    async def scan(processed, *_counts):
        if processed == 1:
            async with get_sessionmaker()() as other:
                (await other.get(InitiativeAsset, row.id)).status = "on_truck"
                await other.commit()

    await _import(db, move, two[0], {**two[1], "Destination RU": "20"},
                  progress=scan, progress_every=1)
    assert (await _stored(move))["sn-2"][0].status == "on_truck"


# ── nothing changed ──────────────────────────────────────────────────

FULL = {"Serial Number": "SN-1", "Asset Name": "web-01", "RFID Tag": "100568",
        "Priority": "Wave 1", "Disposition": "Relocate", "Owner": "Platform",
        "Source Pod": "14", "Source Rack": "A1", "Source RU": "12", "Source Position": "Front",
        "Destination Pod": "9", "Destination Rack": "B1", "Destination RU": "24.5",
        "Destination Position": "Rear", "Data 1": "sw1:1", "Mgmt 1": "mg:1",
        "Vendor Involvement": "yes"}


async def test_the_same_file_twice_changes_nothing(db):
    move = await _move(db)
    bare = {"Serial Number": "SN-2"}
    await _import(db, move, FULL, bare)
    await _set(db, move, status="racked", status_at=LONG_AGO, destination_verified=True,
               ft_updated_at=LONG_AGO, ft_location_changed=True,
               ft_changes={"job_id": "earlier", "status": "labeled", "fields": {
                   "owner": {"from": "Ops", "to": "Platform"}}})
    before = await _stored(move)

    result = await _import(db, move, FULL, bare, job_id=uuid.uuid4())

    assert _said(result) == [("unchanged", "No changes")] * 2
    assert (result["summary"]["created"], result["summary"]["updated"],
            result["summary"]["unchanged"]) == (0, 0, 2)
    after = await _stored(move)
    for serial, (row, asset) in after.items():
        was, asset_was = before[serial]
        for column in [c.name for c in InitiativeAsset.__table__.columns]:
            assert getattr(row, column) == getattr(was, column), column
        for column in [c.name for c in Asset.__table__.columns]:
            assert getattr(asset, column) == getattr(asset_was, column), column


async def test_formatting_is_not_a_change(db):
    move = await _move(db)
    await _import(db, move, _srv("B1", **{"Destination RU": "12", "Owner": "Platform"}))
    await _set(db, move, disposition="")               # blank either way
    result = await _import(db, move, _srv(
        " B1", **{"Destination RU": "12.0", "Owner": "Platform  ", "Disposition": ""}))
    assert _said(result) == [("unchanged", "No changes")]
    assert (await _one(move))[0].updated_at == LONG_AGO


async def test_a_change_of_case_is_a_change(db):
    move = await _move(db)
    await _import(db, move, _srv(Owner="platform"))
    result = await _import(db, move, _srv(Owner="Platform"))
    assert _said(result) == [
        ("updated", "Asset updated in move. Owner: platform → Platform")]


async def test_an_unchanged_row_still_keeps_the_new_extras_and_matches_its_owner(db):
    client = Client(name="Acme")
    db.add(client)
    await db.flush()
    move = await _move(db, client_id=client.id)
    await _import(db, move, _srv(Owner="Platform", Notes="old"))
    await _set(db, move)
    # a group that nothing has matched the row to yet
    group = ClientGroup(client_id=client.id, name="Platform", name_key="platform")
    db.add(group)
    await db.commit()

    result = await _import(db, move, _srv(Owner="Platform", Notes="new"))
    assert _said(result) == [("unchanged", "No changes")]
    row, _asset = await _one(move)
    assert row.raw_ft["Notes"] == "new"
    assert row.owner_group_id == group.id
    assert row.updated_at == LONG_AGO
    assert _record(row) == NO_RECORD


async def test_a_blank_vendor_cell_leaves_an_unknown_one_unknown(db):
    move = await _move(db)
    await _import(db, move, _srv())
    await _set(db, move, vendor_involved=None)
    result = await _import(db, move, _srv(**{"Vendor Involvement": ""}))
    assert _said(result) == [("unchanged", "No changes")]
    assert (await _one(move))[0].vendor_involved is None

    result = await _import(db, move, _srv(**{"Vendor Involvement": "yes"}))
    assert _said(result) == [
        ("updated", "Asset updated in move. Vendor Involvement: blank → Yes")]
    row, _asset = await _one(move)
    assert row.vendor_involved is True
    assert row.ft_changes["fields"] == {"vendor_involved": {"from": None, "to": True}}


async def test_an_unchanged_row_keeps_its_notes(db):
    move = await _move(db)
    db.add(Asset(serial_number="sn-holder", rfid_tag="100568"))
    await db.commit()
    sheet = _srv(Priority="P" * 40, **{"RFID Tag": "100568"})
    await _import(db, move, sheet)
    message = ("No changes. Priority truncated to 30 characters; RFID tag '100568' skipped: "
               "already assigned to serial 'sn-holder'")
    for write in (False, True):
        assert _said(await _import(db, move, sheet, write=write)) == [("unchanged", message)]


# ── what changed ─────────────────────────────────────────────────────

SOURCE = [("Source Pod", "source_pod", "1", "2"), ("Source Rack", "source_rack", "A1", "A2"),
          ("Source RU", "source_ru", "10", "11"),
          ("Source Position", "source_position", "Front", "Rear")]
DESTINATION = [(header.replace("Source", "Destination"), column.replace("source", "destination"),
                old, new) for header, column, old, new in SOURCE]
OWNER = ("Owner", "owner", "Platform", "Ops")


def _as_stored(column: str, text: str):
    return int(text) if column.endswith("_ru") else text


async def _change_one(db, header, old, new) -> tuple[dict, InitiativeAsset]:
    """A row whose one column goes from old to new, verified at both ends."""
    move = await _move(db)
    await _import(db, move, {"Serial Number": "SN-1", header: old})
    await _set(db, move, source_verified=True, destination_verified=True)
    result = await _import(db, move, {"Serial Number": "SN-1", header: new})
    return result, (await _one(move))[0]


@pytest.mark.parametrize("header, column, old, new", [*SOURCE, OWNER],
                         ids=[c[1] for c in [*SOURCE, OWNER]])
async def test_source_and_owner_changes_do_not_set_location_changed(
        db, header, column, old, new):
    result, row = await _change_one(db, header, old, new)
    assert _said(result) == [("updated", f"Asset updated in move. {header}: {old} → {new}")]
    assert row.ft_updated_at is not None
    assert row.ft_location_changed is False
    assert row.ft_changes == {"job_id": None, "status": "loaded_in_system", "fields": {
        column: {"from": _as_stored(column, old), "to": _as_stored(column, new)}}}
    assert (row.source_verified, row.destination_verified) == (True, True)


@pytest.mark.parametrize("header, column, old, new", DESTINATION,
                         ids=[c[1] for c in DESTINATION])
async def test_a_destination_change_sets_location_changed(db, header, column, old, new):
    result, row = await _change_one(db, header, old, new)
    assert _said(result) == [("updated", f"Asset updated in move. {header}: {old} → {new}")]
    assert row.ft_location_changed is True
    assert row.ft_changes["fields"] == {
        column: {"from": _as_stored(column, old), "to": _as_stored(column, new)}}
    # checked at the old place, so not at the new one
    assert (row.source_verified, row.destination_verified) == (True, None)


async def test_the_latest_update_is_the_one_recorded(db):
    """A move of racks, then a change of owner alone: the destination did not
    change in the latest update."""
    move = await _move(db)
    await _import(db, move, _srv("B1", Owner="Platform"), job_id=uuid.uuid4())
    await _import(db, move, _srv("B2", Owner="Platform"), job_id=uuid.uuid4())
    last = uuid.uuid4()
    await _import(db, move, _srv("B2", Owner="Ops"), job_id=last)
    row, _asset = await _one(move)
    assert row.ft_location_changed is False
    assert row.ft_changes == {"job_id": str(last), "status": "loaded_in_system", "fields": {
        "owner": {"from": "Platform", "to": "Ops"}}}


async def test_every_change_is_in_the_message(db):
    move = await _move(db)
    await _import(db, move, FULL)
    result = await _import(db, move, {
        **FULL, "Destination Rack": "B2", "Owner": "", "Priority": "Wave 2", "Data 1": "sw2:9"})
    assert _said(result) == [("updated", (
        "Asset updated in move. Destination Rack: B1 → B2; Wave: Wave 1 → Wave 2; "
        "Owner: Platform → blank; Cable info changed"))]
    row, _asset = await _one(move)
    assert row.ft_changes["fields"] == {
        "destination_rack": {"from": "B1", "to": "B2"},
        "priority_wave": {"from": "Wave 1", "to": "Wave 2"},
        "owner": {"from": "Platform", "to": None},
        "cable_info": {"changed": True}}


# ── columns in the file, and not ─────────────────────────────────────

async def test_a_column_not_in_the_file_keeps_its_value(db):
    move = await _move(db)
    await _import(db, move, FULL)
    result = await _import(db, move, {"Serial Number": "SN-1", "Destination Rack": "B2"})
    assert _said(result) == [
        ("updated", "Asset updated in move. Destination Rack: B1 → B2")]
    row, asset = await _one(move)
    assert (row.priority_wave, row.disposition, row.owner) == ("Wave 1", "Relocate", "Platform")
    assert (row.source_pod, row.source_rack, row.source_ru, row.source_position) == (
        "14", "A1", Decimal("12"), "Front")
    assert (row.destination_pod, row.destination_ru, row.destination_position) == (
        "9", Decimal("24.5"), "Rear")
    assert row.vendor_involved is True
    assert json.loads(row.cable_info) == {"data_1": "sw1:1", "mgmt_1": "mg:1"}
    assert asset.rfid_tag == "100568".rjust(24, "0")
    # the extras are the new row's
    assert row.raw_ft == {"Serial Number": "SN-1", "Destination Rack": "B2"}


async def test_a_blank_cell_clears_it(db):
    move = await _move(db)
    await _import(db, move, FULL)
    result = await _import(db, move, dict.fromkeys(FULL, "") | {"Serial Number": "SN-1"})
    assert _said(result) == [("updated", (
        "Asset updated in move. Source Pod: 14 → blank; Source Rack: A1 → blank; "
        "Source RU: 12 → blank; Source Position: Front → blank; Destination Pod: 9 → blank; "
        "Destination Rack: B1 → blank; Destination RU: 24.5 → blank; "
        "Destination Position: Rear → blank; Wave: Wave 1 → blank; "
        "Disposition: Relocate → blank; Owner: Platform → blank; Cable info changed; "
        "Vendor Involvement: Yes → No"))]
    row, asset = await _one(move)
    for column in ("priority_wave", "disposition", "owner", "cable_info",
                   "source_pod", "source_rack", "source_ru", "source_position",
                   "destination_pod", "destination_rack", "destination_ru",
                   "destination_position"):
        assert getattr(row, column) is None, column
    assert row.vendor_involved is False
    assert row.ft_changes["fields"]["destination_ru"] == {"from": 24.5, "to": None}
    # a blank cell never clears what is known of the asset itself
    assert (asset.pod_number, asset.rfid_tag) == ("14", "100568".rjust(24, "0"))


async def test_cable_info_survives_a_file_without_cable_columns(db):
    move = await _move(db)
    await _import(db, move, _srv(**{"Data 1": "sw1:1", "Mgmt 1": "mg:1"}))
    before = (await _one(move))[0].cable_info
    result = await _import(db, move, _srv())
    assert _said(result) == [("unchanged", "No changes")]
    assert (await _one(move))[0].cable_info == before


async def test_only_the_cable_columns_in_the_file_change(db):
    move = await _move(db)
    await _import(db, move, _srv(**{"Data 1": "sw1:1", "Data 2": "sw1:2", "Mgmt 1": "mg:1"}))
    result = await _import(db, move, _srv(**{"Data 1": "sw9:9"}))
    assert _said(result) == [("updated", "Asset updated in move. Cable info changed")]
    row, _asset = await _one(move)
    assert json.loads(row.cable_info) == {"data_1": "sw9:9", "data_2": "sw1:2", "mgmt_1": "mg:1"}
    assert row.ft_changes["fields"] == {"cable_info": {"changed": True}}

    await _import(db, move, _srv(**{"Data 1": ""}))
    assert json.loads((await _one(move))[0].cable_info) == {"data_2": "sw1:2", "mgmt_1": "mg:1"}


# ── a serial listed twice, and a job run again ───────────────────────

async def test_a_repeated_serial_keeps_the_first_from(db):
    move, job = await _move(db), uuid.uuid4()
    await _import(db, move, _srv("B1", Owner="Platform"))
    await _set(db, move, status="on_truck")
    result = await _import(db, move, _srv("B2", Owner="Ops"), _srv("B3", Owner="Platform"),
                           job_id=job)
    assert _said(result) == [
        ("updated", "Asset updated in move. Destination Rack: B1 → B2; Owner: Platform → Ops"),
        ("updated", "Asset updated in move. Destination Rack: B2 → B3; Owner: Ops → Platform")]
    row, _asset = await _one(move)
    # the owner is back where it was, so this file did not change it
    assert row.ft_changes == {"job_id": str(job), "status": "on_truck", "fields": {
        "destination_rack": {"from": "B1", "to": "B3"}}}
    assert row.ft_location_changed is True


async def test_a_repeated_serial_that_ends_where_it_began_leaves_the_record_alone(db):
    move = await _move(db)
    await _import(db, move, _srv("B1", Owner="Platform"))
    await _import(db, move, _srv("B1", Owner="Ops"), job_id=uuid.uuid4())
    before = _record((await _one(move))[0])
    await _import(db, move, _srv("B2", Owner="Ops"), _srv("B1", Owner="Ops"),
                  job_id=uuid.uuid4())
    row, _asset = await _one(move)
    assert row.destination_rack == "B1"
    assert _record(row) == before


async def test_a_serial_new_to_the_move_gets_no_record_when_repeated(db):
    move = await _move(db)
    result = await _import(db, move, _srv("B1"), _srv("B2"), _srv("B2"), job_id=uuid.uuid4())
    assert _said(result) == [
        ("created", "Asset added to move"),
        ("updated", "Asset updated in move. Destination Rack: B1 → B2"),
        ("unchanged", "No changes")]
    row, _asset = await _one(move)
    assert row.destination_rack == "B2"
    assert _record(row) == NO_RECORD


async def test_a_rerun_of_the_same_job_keeps_the_first_from(db):
    """The worker stopped after it saved this row, and the job runs again."""
    move, job = await _move(db), uuid.uuid4()
    await _import(db, move, _srv("B1", Owner="Platform"))
    await _set(db, move, status="on_truck")
    await _import(db, move, _srv("B2", Owner="Platform"), job_id=job)
    row, _asset = await _one(move)
    first = _record(row)

    db.expunge_all()
    result = await _import(db, move, _srv("B2", Owner="Platform"), job_id=job)
    assert _said(result) == [("unchanged", "No changes")]
    assert _record((await _one(move))[0]) == first

    # the first run stopped halfway through a serial listed twice
    db.expunge_all()
    await _import(db, move, _srv("B3", Owner="Ops"), job_id=job)
    row, _asset = await _one(move)
    assert row.ft_changes == {"job_id": str(job), "status": "on_truck", "fields": {
        "destination_rack": {"from": "B1", "to": "B3"},
        "owner": {"from": "Platform", "to": "Ops"}}}


# ── the asset itself ─────────────────────────────────────────────────

async def test_a_new_tag_is_not_an_f_t_update(db):
    move = await _move(db)
    await _import(db, move, _srv(**{"RFID Tag": "100568"}))
    await _set(db, move, status="on_truck")
    start = datetime.now(UTC)
    result = await _import(db, move, _srv(**{"RFID Tag": "100569"}), job_id=uuid.uuid4())
    assert _said(result) == [("updated", "Asset updated in move. RFID tag changed")]
    row, asset = await _one(move)
    assert asset.rfid_tag == "100569".rjust(24, "0")
    assert start <= asset.updated_at <= datetime.now(UTC)
    assert _record(row) == NO_RECORD
    assert (row.status, row.updated_at) == ("on_truck", LONG_AGO)


async def test_the_same_source_pod_does_not_reset_the_assets_pod(db):
    move = await _move(db)
    sheet = _srv(**{"Source Pod": "14"})
    await _import(db, move, sheet)
    asset = await db.scalar(select(Asset))
    asset.pod_number = "9"                    # it has moved since
    await db.commit()

    await _import(db, move, {**sheet, "Destination Rack": "B2"})
    assert (await _one(move))[1].pod_number == "9"
    await _import(db, move, {**sheet, "Source Pod": "15"})
    assert (await _one(move))[1].pod_number == "15"


async def test_a_row_moved_from_another_client_is_updated(db):
    acme, bravo = Client(name="Acme"), Client(name="Bravo")
    db.add_all([acme, bravo])
    await db.flush()
    move = await _move(db, client_id=acme.id)
    await _import(db, move, _srv())
    (await db.scalar(select(Asset))).client_id = bravo.id
    await db.commit()

    result = await _import(db, move, _srv(), client_choices={
        "sn-1": {"choice": "continue", "from_client_id": str(bravo.id)}})
    assert _said(result) == [("updated", "Asset updated in move. Moved from Bravo")]
    assert _record((await _one(move))[0]) == NO_RECORD


async def test_an_import_that_sets_the_client_says_so(db):
    """The first list came in before the move had a client."""
    move = await _move(db)
    await _import(db, move, _srv())
    await _set(db, move, status="on_truck")
    client = Client(name="Acme")
    db.add_all([client, Asset(serial_number="sn-2")])
    await db.flush()
    (await db.get(Initiative, move.id)).client_id = client.id
    await db.commit()

    # SN-1 is listed twice; SN-2 exists but is new to the move; SN-3 is new
    sheet = [_srv(), _srv(), {"Serial Number": "SN-2"}, {"Serial Number": "SN-3"}]
    told = [("updated", "Asset updated in move. Client set to Acme"),
            ("unchanged", "No changes"),
            ("created", "Asset added to move. Client set to Acme"),
            ("created", "Asset added to move")]
    assert _said(await _import(db, move, *sheet, write=False)) == told
    assert not db.dirty and not db.new
    assert (await _one(move))[1].client_id is None

    db.expunge_all()
    start = datetime.now(UTC)
    result = await _import(db, move, *sheet, job_id=uuid.uuid4())
    assert _said(result) == told
    assert (result["summary"]["updated"], result["summary"]["unchanged"]) == (1, 1)
    stored = await _stored(move)
    assert {asset.client_id for _, asset in stored.values()} == {client.id}
    row, asset = stored["sn-1"]
    assert start <= asset.updated_at <= datetime.now(UTC)
    # ours, not something the client's list changed
    assert _record(row) == NO_RECORD
    assert (row.status, row.updated_at) == ("on_truck", LONG_AGO)

    again = await _import(db, move, *sheet)
    assert _said(again) == [("unchanged", "No changes")] * 4


# ── the check ────────────────────────────────────────────────────────

async def test_the_check_reports_the_same_result_without_writing(db):
    move = await _move(db)
    known = {**FULL, "Serial Number": "SN-OLD", "RFID Tag": "A1"}
    await _import(db, move, known, {**FULL, "Serial Number": "SN-SAME", "RFID Tag": "A2"})
    await _set(db, move, status="on_truck")
    before = await _stored(move)

    new = {**FULL, "Serial Number": "SN-NEW", "RFID Tag": "A3"}
    sheet = [
        # already on the move, listed four times
        {**known, "Destination Rack": "B2", "Data 1": "sw7:7", "RFID Tag": "A4"},
        {**known, "Destination Rack": "B2", "Data 1": "sw7:7", "RFID Tag": "A4"},
        {**known, "Owner": "", "Source Pod": "15", "RFID Tag": "A4"},
        known,
        {**FULL, "Serial Number": "SN-SAME", "RFID Tag": "A2"},
        # new to the move, listed three times
        new, new, {**new, "Destination RU": "30", "RFID Tag": "A5"},
        # its tag is on a row above by now
        {"Serial Number": "SN-LAST", "RFID Tag": "A5"}]

    check = await _import(db, move, *sheet, write=False)
    assert not db.dirty and not db.new
    await db.commit()
    after = await _stored(move)
    assert after.keys() == before.keys()
    for serial, (row, asset) in after.items():
        assert row.updated_at == asset.updated_at == LONG_AGO
        assert _record(row) == NO_RECORD
        assert row.destination_rack == before[serial][0].destination_rack
        assert asset.rfid_tag == before[serial][1].rfid_tag

    db.expunge_all()
    result = await _import(db, move, *sheet, job_id=uuid.uuid4())
    assert _said(check) == _said(result)
    assert [status for status, _ in _said(check)] == [
        "updated", "unchanged", "updated", "updated", "unchanged",
        "created", "unchanged", "updated", "created"]
    for count in ("created", "updated", "unchanged", "review", "errors"):
        assert check["summary"][count] == result["summary"][count], count
