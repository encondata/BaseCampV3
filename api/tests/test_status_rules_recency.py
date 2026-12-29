"""An older scan never overwrites a newer status or location
(status_rules/recency.py). Kiosks queue scans while offline and send them
late, so most tests here process a scan taken at 09:00 after one taken at
14:00, through the real scan worker. The rest cover who else dates a status
or a location: hand edits and bulk updates do, a re-uploaded From-To list
does not."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from serversherpa.assets import bulk_update
from serversherpa.db.engine import get_sessionmaker
from serversherpa.db.models import (
    Asset, Container, ContainerAsset, ImportJob, Initiative, InitiativeAsset, ProcessedScan,
    RawScan, Site, StatusRuleExecution,
)
from serversherpa.imports.move_assets import run_import
from serversherpa.imports.worker import run_once as run_import_worker
from serversherpa.racks.recheck import recheck_placement
from serversherpa.scans import worker
from serversherpa.status_rules.engine import invalidate_cache
from tests.test_asset_bulk_update_apply import mk_job, mk_person
from tests.test_assets_api import login
from tests.test_initiative_status_scans_api import _attached
from tests.test_move_asset_import_commit import _row
from tests.test_status_rules_engine import _rule

OLDER = "older_than_current"
START_OF_YESTERDAY = (datetime.now(UTC) - timedelta(days=1)).replace(
    hour=0, minute=0, second=0, microsecond=0)


def _at(hour: int, minute: int = 0) -> datetime:
    """A time yesterday, so nothing here is ever later than now."""
    return START_OF_YESTERDAY + timedelta(hours=hour, minutes=minute)


@pytest.fixture(autouse=True)
def _fresh_cache():
    invalidate_cache()
    yield
    invalidate_cache()


# ── fixtures ────────────────────────────────────────────────────────

def _sets_both(status, *, trigger=None):
    """A rule that sets the roster row and the asset to `status`."""
    return _rule(f"Set {status}", status=trigger or status, actions=(
        ("set_initiative_asset_status", {"status": status}),
        ("set_asset_status", {"status": status})))


async def _on_move(db, *, serial="SN-1", name="Move M", **asset_fields):
    """An asset on an in-progress move: (move, asset, roster row)."""
    move = Initiative(name=name, initiative_type="move", status="in_progress")
    asset = Asset(serial_number=serial, status="unknown", **asset_fields)
    db.add_all([move, asset])
    await db.flush()
    row = InitiativeAsset(initiative_id=move.id, asset_id=asset.id)
    db.add(row)
    await db.commit()
    return move, asset, row


async def _scan(db, value, status, taken, *, received=None, move=None, site=None,
                location="") -> int:
    """Save one raw scan taken at `taken` and received at `received`."""
    raw = RawScan(scanned_value=value, scan_type="barcode", status=status,
                  scanned_at=taken, created_at=received or taken,
                  initiative_id=move.id if move is not None else None,
                  site_id=site.id if site is not None else None,
                  location_detail=location)
    db.add(raw)
    await db.commit()
    return raw.id


async def _process(db, value, status, taken, **kw) -> list[tuple]:
    """Save a scan and process it now; what each action of its rules did, as
    (action, applied, reason)."""
    raw_id = await _scan(db, value, status, taken, **kw)
    assert await worker.process_raw_scan(get_sessionmaker(), raw_id) == "matched"
    return await _outcomes(ProcessedScan.raw_scan_id == raw_id)


async def _outcomes(*where) -> list[tuple]:
    async with get_sessionmaker()() as s:
        rows = await s.scalars(
            select(StatusRuleExecution.actions_applied)
            .join(ProcessedScan, ProcessedScan.id == StatusRuleExecution.processed_scan_id)
            .where(*where).order_by(StatusRuleExecution.id))
        return [(e["action_type"], e["applied"], e.get("reason"))
                for applied in rows for e in applied if "action_type" in e]


async def _now_says(thing):
    """The row as a brand-new session reads it."""
    async with get_sessionmaker()() as s:
        return await s.get(type(thing), thing.id)


# ── the rule itself ─────────────────────────────────────────────────

def test_happened_at_is_the_scan_time_but_never_after_it_was_received():
    from serversherpa.status_rules.recency import happened_at

    scan = ProcessedScan(scanned_at=_at(9), processed_at=_at(15))
    assert happened_at(scan) == _at(9)
    assert happened_at(scan, _at(14)) == _at(9)
    fast_clock = ProcessedScan(scanned_at=_at(20), processed_at=_at(15))
    assert happened_at(fast_clock) == _at(15)
    assert happened_at(fast_clock, _at(14)) == _at(14)


def test_is_older_only_against_a_known_later_time():
    from serversherpa.status_rules.recency import OLDER_REASON, is_older

    assert is_older(_at(9), _at(14)) is True
    assert is_older(_at(14), _at(14)) is False
    assert is_older(_at(15), _at(14)) is False
    assert is_older(_at(9), None) is False
    assert OLDER_REASON == OLDER


# ── late scans: status ──────────────────────────────────────────────

async def test_late_scan_does_not_overwrite_a_newer_status(db):
    move, asset, row = await _on_move(db)
    db.add_all([_sets_both("racked"), _sets_both("loaded_in_system")])
    await db.commit()

    assert await _process(db, "SN-1", "racked", _at(14), move=move) == [
        ("set_initiative_asset_status", True, None), ("set_asset_status", True, None)]
    late = await _process(db, "SN-1", "loaded_in_system", _at(9), received=_at(15), move=move)

    row, asset = await _now_says(row), await _now_says(asset)
    assert (row.status, asset.status) == ("racked", "racked")
    assert late == [("set_initiative_asset_status", False, OLDER),
                    ("set_asset_status", False, OLDER)]
    assert row.status_at == asset.status_at == _at(14)


async def test_late_scan_does_not_overwrite_a_hand_edit(client, db, seeded_user):
    hdrs = await login(client)
    iid, asset, out = await _attached(client, db, hdrs)
    db.add_all([_sets_both("racked"), _sets_both("loaded_in_system")])
    await db.commit()

    before = datetime.now(UTC)
    resp = await client.patch(f"/initiatives/assets/{out['id']}", headers=hdrs,
                              json={"status": "racked"})
    assert resp.status_code == 200, resp.text
    # the edit's own rules are not refused by the time the edit just wrote
    edit = (await db.scalars(select(ProcessedScan))).one()
    assert await _outcomes(ProcessedScan.id == edit.id) == [
        ("set_initiative_asset_status", True, None), ("set_asset_status", True, None)]

    move = await db.get(Initiative, uuid.UUID(iid))
    late = await _process(db, "SN-9", "loaded_in_system", _at(9),
                          received=datetime.now(UTC), move=move)

    row = await _now_says(InitiativeAsset(id=uuid.UUID(out["id"])))
    asset = await _now_says(asset)
    assert (row.status, asset.status) == ("racked", "racked")
    assert late == [("set_initiative_asset_status", False, OLDER),
                    ("set_asset_status", False, OLDER)]
    assert row.status_at == asset.status_at == edit.scanned_at
    assert before <= row.status_at <= datetime.now(UTC)


async def test_one_refused_action_never_stops_the_rest(db):
    """The asset's status is newer than the scan and is kept; the roster
    row, which nothing has dated yet, still takes the scan's."""
    move, asset, row = await _on_move(db, status_at=_at(14))
    db.add(_rule("Rack it", status="racked", actions=(
        ("set_asset_status", {"status": "racked"}),
        ("set_initiative_asset_status", {"status": "racked"}))))
    await db.commit()

    assert await _process(db, "SN-1", "racked", _at(9), received=_at(15), move=move) == [
        ("set_asset_status", False, OLDER),
        ("set_initiative_asset_status", True, None)]
    assert (await _now_says(asset)).status == "unknown"
    assert (await _now_says(row)).status == "racked"


async def test_late_scan_for_another_move_updates_that_moves_row(db):
    first, asset, first_row = await _on_move(db)
    second = Initiative(name="Move N", initiative_type="move", status="in_progress")
    db.add(second)
    await db.flush()
    second_row = InitiativeAsset(initiative_id=second.id, asset_id=asset.id)
    db.add_all([second_row, _sets_both("racked"), _sets_both("in_transit")])
    await db.commit()

    await _process(db, "SN-1", "racked", _at(14), move=first)
    late = await _process(db, "SN-1", "in_transit", _at(9), received=_at(15), move=second)

    assert late == [("set_initiative_asset_status", True, None),
                    ("set_asset_status", False, OLDER)]
    second_row = await _now_says(second_row)
    assert (second_row.status, second_row.status_at) == ("in_transit", _at(9))
    assert (await _now_says(first_row)).status == "racked"
    assert (await _now_says(asset)).status == "racked"


async def test_newer_scan_without_a_rule_does_not_block_an_older_one(db):
    move, asset, row = await _on_move(db)
    db.add(_sets_both("racked"))
    await db.commit()

    assert await _process(db, "SN-1", "in_transit", _at(14), move=move) == []
    assert await _process(db, "SN-1", "racked", _at(9), received=_at(15), move=move) == [
        ("set_initiative_asset_status", True, None), ("set_asset_status", True, None)]
    assert (await _now_says(row)).status == "racked"
    assert (await _now_says(asset)).status == "racked"


async def test_future_dated_scan_does_not_block_later_scans(db):
    """A kiosk with a fast clock: the scan counts from when it was received."""
    move, asset, row = await _on_move(db)
    db.add_all([_sets_both("racked"), _sets_both("in_transit")])
    await db.commit()
    tomorrow = datetime.now(UTC) + timedelta(days=1)

    applied = [("set_initiative_asset_status", True, None), ("set_asset_status", True, None)]
    assert await _process(db, "SN-1", "racked", tomorrow, received=_at(10),
                          move=move) == applied
    assert (await _now_says(row)).status_at == _at(10)
    assert await _process(db, "SN-1", "in_transit", _at(10, 5), move=move) == applied
    assert (await _now_says(row)).status == "in_transit"
    assert (await _now_says(asset)).status == "in_transit"


async def test_scans_in_order_apply_as_before(db):
    move, asset, row = await _on_move(db)
    db.add_all([_sets_both("in_transit"), _sets_both("racked")])
    await db.commit()

    applied = [("set_initiative_asset_status", True, None), ("set_asset_status", True, None)]
    assert await _process(db, "SN-1", "in_transit", _at(9), move=move) == applied
    assert await _process(db, "SN-1", "racked", _at(14), move=move) == applied
    row, asset = await _now_says(row), await _now_says(asset)
    assert (row.status, asset.status) == ("racked", "racked")
    assert row.status_at == asset.status_at == _at(14)


async def test_same_time_applies(db):
    move, asset, row = await _on_move(db)
    db.add_all([_sets_both("in_transit"), _sets_both("racked")])
    await db.commit()

    await _process(db, "SN-1", "in_transit", _at(9), move=move)
    assert await _process(db, "SN-1", "racked", _at(9), move=move) == [
        ("set_initiative_asset_status", True, None), ("set_asset_status", True, None)]
    assert (await _now_says(row)).status == "racked"


# ── late scans: site and location ───────────────────────────────────

async def test_late_scan_does_not_move_the_asset_back(db):
    move, asset, _row_ = await _on_move(db)
    dock, hall = Site(name="Dock"), Site(name="Hall")
    db.add_all([dock, hall])
    for status in ("in_transit", "racked"):
        db.add(_rule(f"Place on {status}", status=status, actions=(
            ("set_asset_location_from_scan", {"fields": "both"}),)))
    await db.commit()

    assert await _process(db, "SN-1", "racked", _at(14), site=hall, location="R4 RU10",
                          move=move) == [("set_asset_location_from_scan", True, None)]
    assert await _process(db, "SN-1", "in_transit", _at(9), received=_at(15), site=dock,
                          location="Bay 2", move=move) == [
        ("set_asset_location_from_scan", False, OLDER)]
    asset = await _now_says(asset)
    assert (asset.site_id, asset.location_detail) == (hall.id, "R4 RU10")
    assert asset.location_at == _at(14)
    assert asset.status_at is None      # a location says nothing about the status


@pytest.mark.parametrize("action,params", [
    ("set_asset_location_from_scan", {"fields": "both"}),
    ("set_asset_location_from_scan", {"fields": "site"}),
    ("set_asset_location_from_scan", {"fields": "location"}),
    ("set_asset_location_from_initiative", {"side": "destination"}),
    ("set_asset_location_from_container", {}),
    ("clear_asset_location", {}),
    ("clear_asset_site", {}),
])
async def test_every_location_action_asks_and_dates_the_location(db, action, params):
    old, new = Site(name="Old hall"), Site(name="New hall")
    db.add_all([old, new])
    await db.flush()
    move, asset, row = await _on_move(db, site_id=old.id, location_detail="Old spot",
                                      location_at=_at(12))
    move.destination_site_id = new.id
    row.destination_rack, row.destination_ru = "R9", Decimal("3")
    crate = Container(name="crate-1")
    db.add_all([crate, _rule("Place", status="racked", actions=((action, params),))])
    await db.flush()
    db.add(ContainerAsset(container_id=crate.id, asset_id=asset.id))
    await db.commit()
    scan = {"site": new, "location": "New spot", "move": move}

    assert await _process(db, "SN-1", "racked", _at(9), received=_at(15), **scan) == [
        (action, False, OLDER)]
    after = await _now_says(asset)
    assert (after.site_id, after.location_detail) == (old.id, "Old spot")
    assert after.location_at == _at(12)

    assert await _process(db, "SN-1", "racked", _at(14), **scan) == [(action, True, None)]
    after = await _now_says(asset)
    assert (after.site_id, after.location_detail) != (old.id, "Old spot")
    assert after.location_at == _at(14)


# ── late scans: verified, containers ────────────────────────────────

def _verify(value, *, status):
    return _rule(f"Verified {value}", status=status, actions=(
        ("set_initiative_asset_verified", {"side": "destination", "value": value}),))


async def test_late_scan_still_marks_the_side_verified(db):
    move, _asset, row = await _on_move(db)
    db.add_all([_sets_both("racked"), _verify(True, status="in_transit")])
    await db.commit()

    await _process(db, "SN-1", "racked", _at(14), move=move)
    assert await _process(db, "SN-1", "in_transit", _at(9), received=_at(15), move=move) == [
        ("set_initiative_asset_verified", True, None)]
    row = await _now_says(row)
    assert row.destination_verified is True
    assert row.status_at == _at(14)         # verifying dates nothing


async def test_late_scan_does_not_clear_verified(db):
    move, _asset, row = await _on_move(db)
    row.destination_verified = True
    db.add_all([_sets_both("racked"), _verify(False, status="in_transit")])
    await db.commit()

    await _process(db, "SN-1", "racked", _at(14), move=move)
    assert await _process(db, "SN-1", "in_transit", _at(9), received=_at(15), move=move) == [
        ("set_initiative_asset_verified", False, OLDER)]
    assert (await _now_says(row)).destination_verified is True
    # a scan newer than the row's status clears it, and still dates nothing
    assert await _process(db, "SN-1", "in_transit", _at(16), move=move) == [
        ("set_initiative_asset_verified", True, None)]
    row = await _now_says(row)
    assert row.destination_verified is False
    assert row.status_at == _at(14)


async def test_late_container_scan_does_not_overwrite_status(db):
    crate = Container(name="crate-17")
    db.add(crate)
    for trigger, status in (("racked", "packed"), ("in_transit", "available")):
        db.add(_rule(f"Crate {status}", status=trigger, match="container", actions=(
            ("set_container_status", {"status": status}),)))
    await db.commit()

    assert await _process(db, "crate-17", "racked", _at(14)) == [
        ("set_container_status", True, None)]
    assert await _process(db, "crate-17", "in_transit", _at(9), received=_at(15)) == [
        ("set_container_status", False, OLDER)]
    crate = await _now_says(crate)
    assert (crate.status, crate.status_at) == ("packed", _at(14))


async def test_late_scan_does_not_move_container_audit_back(db, seeded_user):
    crate = Container(name="crate-17", audit_by=seeded_user.id)
    db.add_all([crate, _rule("Audit", status="racked", match="container", actions=(
        ("touch_container_audit", {}),))])
    await db.commit()

    assert await _process(db, "crate-17", "racked", _at(9)) == [
        ("touch_container_audit", True, None)]
    assert await _process(db, "crate-17", "racked", _at(14)) == [
        ("touch_container_audit", True, None)]
    assert await _process(db, "crate-17", "racked", _at(10), received=_at(15)) == [
        ("touch_container_audit", False, OLDER)]
    crate = await _now_says(crate)
    assert crate.last_audit_at == _at(14)
    assert crate.status_at is None

    # a fast clock is held to when the scan was received here too
    assert await _process(db, "crate-17", "racked", datetime.now(UTC) + timedelta(days=1),
                          received=_at(16)) == [("touch_container_audit", True, None)]
    assert (await _now_says(crate)).last_audit_at == _at(16)
    assert await _process(db, "crate-17", "racked", _at(16, 5)) == [
        ("touch_container_audit", True, None)]


# ── two writers at the same moment ──────────────────────────────────

async def test_late_scan_waits_for_an_edit_in_flight_and_sees_it(db):
    """The worker has already read the asset when a hand edit commits: it
    waits for the row and compares with what the edit wrote."""
    _move, asset, _row_ = await _on_move(db, last_seen_at=_at(20))
    db.add(_rule("Load it", status="loaded_in_system", actions=(
        ("set_asset_status", {"status": "loaded_in_system"}),)))
    await db.commit()
    raw_id = await _scan(db, "SN-1", "loaded_in_system", _at(9), received=_at(15))

    async with get_sessionmaker()() as editing:
        mine = await editing.get(Asset, asset.id)
        mine.status, mine.status_at = "racked", datetime.now(UTC)
        await editing.flush()           # the edit holds the row, uncommitted
        scan = asyncio.create_task(worker.process_raw_scan(get_sessionmaker(), raw_id))
        await asyncio.sleep(0.5)
        assert not scan.done()
        await editing.commit()
    assert await scan == "matched"

    assert (await _now_says(asset)).status == "racked"
    assert await _outcomes(ProcessedScan.raw_scan_id == raw_id) == [
        ("set_asset_status", False, OLDER)]


# ── everyone else who writes a status or a location ─────────────────

async def test_asset_edit_dates_only_what_it_changes(client, db, seeded_user):
    hdrs = await login(client)
    site = Site(name="Hall")
    asset = Asset(serial_number="SN-1", status="active", location_detail="R1")
    db.add_all([site, asset])
    await db.commit()
    url = f"/assets/{asset.id}"

    async def patch(**body):
        resp = await client.patch(url, headers=hdrs, json=body)
        assert resp.status_code == 200, resp.text
        return await _now_says(asset)

    after = await patch(name="srv-1", status="active", location_detail="R1", site_id=None)
    assert (after.status_at, after.location_at) == (None, None)

    start = datetime.now(UTC)
    after = await patch(status="racked")
    assert start <= after.status_at <= datetime.now(UTC)
    assert after.location_at is None

    start = datetime.now(UTC)
    after = await patch(location_detail="R2")
    assert start <= after.location_at <= datetime.now(UTC)
    assert after.status_at < start

    start = datetime.now(UTC)
    after = await patch(site_id=str(site.id))
    assert start <= after.location_at <= datetime.now(UTC)


async def test_an_edits_own_rules_may_still_move_the_asset(client, db, seeded_user):
    """One edit sets the status and the location: the status rule that
    places the asset runs after both and is not refused."""
    hdrs = await login(client)
    move, asset, row = await _on_move(db)
    row.destination_rack = "R9"
    db.add(_rule("Place", status="racked", actions=(
        ("set_asset_location_from_initiative", {"side": "destination"}),)))
    await db.commit()

    resp = await client.patch(f"/assets/{asset.id}", headers=hdrs,
                              json={"status": "racked", "location_detail": "Dock"})
    assert resp.status_code == 200, resp.text
    asset = await _now_says(asset)
    assert asset.location_detail == "R9"
    assert asset.location_at == asset.status_at


async def test_container_edit_dates_a_changed_status(client, db, seeded_user):
    hdrs = await login(client)
    crate = Container(name="crate-17", status="available")
    db.add(crate)
    await db.commit()

    async def patch(**body):
        resp = await client.patch(f"/containers/{crate.id}", headers=hdrs, json=body)
        assert resp.status_code == 200, resp.text
        return await _now_says(crate)

    after = await patch(status="available", location_detail="Dock 3")
    assert after.status_at is None
    start = datetime.now(UTC)
    after = await patch(status="packed")
    assert start <= after.status_at <= datetime.now(UTC)


async def test_bulk_update_dates_what_it_changes(db):
    me = await mk_person(db)
    status, place, name = (Asset(legacy_id=100 + i, serial_number=f"SN-{i}", status="active")
                           for i in range(3))
    db.add_all([status, place, name])
    await db.commit()
    start = datetime.now(UTC)
    await mk_job(db, me, "asset_id,status,location,name\n"
                         "100,Racked,,\n101,,R7,\n102,,,srv-3\n",
                 options={"approve_all": True})
    assert await run_import_worker(get_sessionmaker())
    end = datetime.now(UTC)

    status, place, name = [await _now_says(a) for a in (status, place, name)]
    assert status.status == "racked" and start <= status.status_at <= end
    assert status.location_at is None
    assert place.location_detail == "R7" and start <= place.location_at <= end
    assert place.status_at is None
    assert (name.name, name.status_at, name.location_at) == ("srv-3", None, None)


async def test_a_reuploaded_list_dates_nothing(db):
    """It keeps the status of the rows already on the move, so a scan taken
    before it and received after it still counts."""
    move = Initiative(name="Move M", initiative_type="move", status="in_progress")
    db.add_all([move, _sets_both("racked"), _sets_both("on_truck")])
    await db.commit()

    async def upload(rack, *serials):
        await run_import(db, initiative_id=move.id, added_by=None, write=True,
                         rows=[_row(n, serial_number=s, destination_rack=rack)
                               for n, s in enumerate(serials, 2)])
        rows = await db.execute(
            select(Asset.serial_number, InitiativeAsset)
            .join(InitiativeAsset, InitiativeAsset.asset_id == Asset.id))
        return {serial: await _now_says(row) for serial, row in rows}

    # a new row is not dated, even when the file lists it twice
    rows = await upload("R1", "sn-1", "sn-1")
    assert rows["sn-1"].status_at is None

    await _process(db, "sn-1", "on_truck", _at(14), move=move)
    rows = await upload("R2", "sn-1", "sn-2")
    assert (rows["sn-1"].status, rows["sn-1"].status_at) == ("on_truck", _at(14))
    assert rows["sn-1"].destination_rack == "R2"
    assert (rows["sn-2"].status, rows["sn-2"].status_at) == ("loaded_in_system", None)

    late = await _process(db, "sn-1", "racked", _at(15), received=datetime.now(UTC), move=move)
    assert late[0] == ("set_initiative_asset_status", True, None)
    after = await _now_says(rows["sn-1"])
    assert (after.status, after.status_at) == ("racked", _at(15))


async def _scan_during_a_run(value, *, site=None, location="") -> datetime:
    """A scan taken, received and processed right now, in sessions of its own, while an import
    is between two of its lines. Returns when it was taken."""
    async with get_sessionmaker()() as s:
        taken = datetime.now(UTC)
        raw_id = await _scan(s, value, "racked", taken, site=site, location=location)
    assert await worker.process_raw_scan(get_sessionmaker(), raw_id) == "matched"
    assert {(applied, reason) for _action, applied, reason in await _outcomes(
        ProcessedScan.raw_scan_id == raw_id)} == {(True, None)}
    return taken


async def test_a_reuploaded_list_keeps_what_a_scan_set_while_it_ran(db):
    """A scan of the second line's asset lands after the import started and read
    its row. The line is written after it, and leaves the scan's status and date."""
    move, _asset, row = await _on_move(db, serial="sn-2")
    row.status = "in_transit"
    db.add(_sets_both("racked"))
    await db.commit()
    scans = []

    async def progress(processed, *_counts):
        if processed == 1:
            scans.append(await _scan_during_a_run("sn-2"))

    await run_import(db, initiative_id=move.id, added_by=None, write=True,
                     rows=[_row(2, serial_number="sn-1"),
                           _row(3, serial_number="sn-2", destination_rack="R2")],
                     progress=progress, progress_every=1)

    row = await _now_says(row)
    assert (row.status, row.status_at) == ("racked", scans[0])
    assert row.destination_rack == "R2"


async def test_a_bulk_update_dates_each_location_when_it_comes_to_it(db, monkeypatch):
    monkeypatch.setattr(bulk_update, "PROGRESS_EVERY", 1)
    me = await mk_person(db)
    first, second = (Asset(legacy_id=100 + i, serial_number=f"SN-{i}", status="active")
                     for i in range(2))
    db.add_all([first, second, _rule("Place", status="racked", actions=(
        ("set_asset_location_from_scan", {"fields": "location"}),))])
    await db.commit()
    job_id = await mk_job(db, me, "asset_id,location\n100,R7\n101,R8\n",
                          options={"approve_all": True}, status="running")
    scans = []

    async def progress(processed):
        if processed == 1:
            scans.append(await _scan_during_a_run("SN-1", location="Dock"))

    await bulk_update.apply_job(db, await db.get(ImportJob, job_id), progress=progress)

    second = await _now_says(second)
    assert second.location_detail == "R8"
    assert scans[0] <= second.location_at <= datetime.now(UTC)


async def test_placement_check_dates_nothing_so_a_late_scan_still_counts(db):
    """The check only restates rows nothing has moved on yet. Had the late
    scan arrived in time, the check would have left the row alone."""
    move, _asset, row = await _on_move(db)
    other = Asset(serial_number="SN-2")
    db.add_all([other, _sets_both("racked")])
    await db.flush()
    db.add(InitiativeAsset(initiative_id=move.id, asset_id=other.id,
                           destination_rack="R1", destination_ru=Decimal("10")))
    row.destination_rack, row.destination_ru = "R1", Decimal("10")
    await db.commit()
    assert (await recheck_placement(db, move.id))["collisions"] == 2
    await db.commit()
    row = await _now_says(row)
    assert (row.status, row.status_at) == ("location_collision", None)

    await _process(db, "SN-1", "racked", _at(9), received=datetime.now(UTC), move=move)
    assert (await _now_says(row)).status == "racked"
