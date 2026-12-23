"""In which order a scan and its status rules lock what they write: the asset, then its roster
row, then its container, whatever order a rule lists its actions in (status_rules/catalog.py
lock_rows). A From-To import and a roster edit go the same way, so none of them can hold what
another waits for."""

import asyncio
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, text, update

from serversherpa.db.engine import get_sessionmaker
from serversherpa.db.models import Asset, Container, ContainerAsset, InitiativeAsset, ProcessedScan
from serversherpa.scans import manual, worker
from serversherpa.status_rules import catalog
from serversherpa.status_rules.engine import invalidate_cache
from tests.test_assets_api import login
from tests.test_status_rules_engine import _rule
from tests.test_status_rules_recency import OLDER, _at, _now_says, _on_move, _outcomes, _scan
from tests.test_truck_crates import _waiting

ROSTER_FIRST = (("set_initiative_asset_status", {"status": "racked"}),
                ("set_asset_status", {"status": "racked"}))
ASSET_FIRST = tuple(reversed(ROSTER_FIRST))
APPLIED = [("set_initiative_asset_status", True, None), ("set_asset_status", True, None)]


@pytest.fixture(autouse=True)
def _fresh_cache():
    invalidate_cache()
    yield
    invalidate_cache()


def _process(raw_id) -> asyncio.Task:
    return asyncio.create_task(worker.process_raw_scan(get_sessionmaker(), raw_id))


async def _until_waiting(n: int) -> None:
    """Until `n` sessions wait for a lock, watched from a session of its own (the test's rows
    stay loaded)."""
    async with get_sessionmaker()() as watching:
        await _waiting(watching, n)


async def test_a_rule_that_lists_the_roster_row_first_still_locks_the_asset_first(db):
    """An import has written the asset and comes to its roster row, while a scan of the asset
    runs a rule that names the roster row first."""
    # seen later than the scan: the scan itself doesn't write to the asset
    move, asset, row = await _on_move(db, last_seen_at=_at(20))
    db.add(_rule("Rack it", status="racked", actions=ROSTER_FIRST))
    await db.commit()
    raw_id = await _scan(db, "SN-1", "racked", _at(9), move=move)

    async with get_sessionmaker()() as importing:
        await importing.execute(update(Asset).where(Asset.id == asset.id).values(pod_number="P1"))
        scan = _process(raw_id)
        await _until_waiting(1)
        await importing.execute(update(InitiativeAsset).where(InitiativeAsset.id == row.id)
                                .values(owner="Ops"))
        await importing.commit()
    assert await scan == "matched"

    assert await _outcomes(ProcessedScan.raw_scan_id == raw_id) == APPLIED
    row, asset = await _now_says(row), await _now_says(asset)
    assert (row.status, row.owner) == ("racked", "Ops")
    assert (asset.status, asset.pod_number) == ("racked", "P1")


async def test_a_later_rule_counts_too(db):
    """The first rule writes the container only, the second one the asset."""
    move, asset, _row = await _on_move(db, last_seen_at=_at(20))
    crate = Container(name="crate-1")
    db.add_all([crate,
                _rule("Crate", status="racked", priority=1, actions=(
                    ("set_container_status", {"status": "packed"}),)),
                _rule("Asset", status="racked", priority=2, actions=(
                    ("set_asset_status", {"status": "racked"}),))])
    await db.flush()
    db.add(ContainerAsset(container_id=crate.id, asset_id=asset.id))
    await db.commit()
    raw_id = await _scan(db, "SN-1", "racked", _at(9), move=move)

    async with get_sessionmaker()() as other:
        await other.execute(update(Asset).where(Asset.id == asset.id).values(pod_number="P1"))
        scan = _process(raw_id)
        await _until_waiting(1)
        await other.execute(update(Container).where(Container.id == crate.id)
                            .values(location_detail="Dock"))
        await other.commit()
    assert await scan == "matched"
    assert (await _now_says(crate)).status == "packed"
    assert (await _now_says(asset)).status == "racked"


async def _edit_and_late_scan(client, db):
    """An asset on a move, a rule for each of the two statuses, a scan of it taken before now,
    and the roster edit to send: (roster row, asset, raw scan id, the request)."""
    hdrs = await login(client)
    move, asset, row = await _on_move(db, last_seen_at=_at(20))
    for status in ("racked", "in_transit"):
        db.add(_rule(f"Set {status}", status=status, actions=tuple(
            (action, {"status": status}) for action, _ in ASSET_FIRST)))
    await db.commit()
    raw_id = await _scan(db, "SN-1", "racked", _at(9), move=move)
    return row, asset, raw_id, client.patch(
        f"/initiatives/assets/{row.id}", headers=hdrs, json={"status": "in_transit"})


async def test_a_scan_waits_for_a_roster_edit_and_does_not_undo_it(
        client, db, seeded_user, monkeypatch):
    """The edit has written its roster row and is about to run its rules, which write the
    asset. A late scan of that asset comes in now: it must not take the asset first."""
    row, asset, raw_id, edit = await _edit_and_late_scan(client, db)
    row_written, go_on = asyncio.Event(), asyncio.Event()
    run_rules = manual.apply_rules

    async def paused(*args, **kwargs):
        row_written.set()
        await go_on.wait()
        return await run_rules(*args, **kwargs)

    monkeypatch.setattr(manual, "apply_rules", paused)
    editing = asyncio.create_task(edit)
    await asyncio.wait_for(row_written.wait(), 15)
    scan = _process(raw_id)
    await _until_waiting(1)
    go_on.set()

    resp = await editing
    assert resp.status_code == 200, resp.text
    assert await scan == "matched"
    assert await _outcomes(ProcessedScan.raw_scan_id == raw_id) == [
        ("set_asset_status", False, OLDER), ("set_initiative_asset_status", False, OLDER)]
    row, asset = await _now_says(row), await _now_says(asset)
    assert (row.status, asset.status) == ("in_transit", "in_transit")


async def test_a_roster_edit_waits_for_a_scan_and_stands(client, db, seeded_user, monkeypatch):
    """The other way around: the scan has written both rows when the edit is sent."""
    row, asset, raw_id, edit = await _edit_and_late_scan(client, db)
    written, go_on = asyncio.Event(), asyncio.Event()
    run_rules = worker.apply_rules

    async def paused(*args, **kwargs):
        ran = await run_rules(*args, **kwargs)
        written.set()
        await go_on.wait()
        return ran

    monkeypatch.setattr(worker, "apply_rules", paused)
    scan = _process(raw_id)
    await asyncio.wait_for(written.wait(), 15)
    editing = asyncio.create_task(edit)
    await _until_waiting(1)
    go_on.set()

    assert await scan == "matched"
    resp = await editing
    assert resp.status_code == 200, resp.text
    assert await _outcomes(ProcessedScan.raw_scan_id == raw_id) == list(reversed(APPLIED))
    row, asset = await _now_says(row), await _now_says(asset)
    assert (row.status, asset.status) == ("in_transit", "in_transit")
    assert row.status_at > _at(20) and asset.status_at > _at(20)


async def test_no_lock_when_no_rule_applies(db):
    """A rule whose conditions aren't met writes nothing and waits for nobody."""
    move, asset, row = await _on_move(db, last_seen_at=_at(20))
    db.add(_rule("Never", status="racked", actions=ROSTER_FIRST,
                 conditions=(("asset.status", "equals", "racked"),)))
    await db.commit()
    raw_id = await _scan(db, "SN-1", "racked", _at(9), move=move)

    async with get_sessionmaker()() as other:
        await other.execute(select(Asset.id).where(Asset.id == asset.id).with_for_update(
            key_share=True))
        await other.execute(select(InitiativeAsset.id).where(InitiativeAsset.id == row.id)
                            .with_for_update(key_share=True))
        assert await asyncio.wait_for(_process(raw_id), 15) == "matched"
        await other.rollback()


# ── what each action says it writes ─────────────────────────────────

PARAMS = {
    "set_asset_status": {"status": "racked"},
    "set_initiative_asset_status": {"status": "racked"},
    "set_container_status": {"status": "packed"},
    "set_asset_location_from_scan": {"fields": "both"},
    "set_asset_location_from_initiative": {"side": "destination"},
    "set_initiative_asset_verified": {"side": "destination", "value": True},
}
NOT_ROWS = {"notify"}       # writes a notice and its own record, none of the three


@pytest.mark.parametrize("key", sorted(catalog.ACTIONS))
async def test_every_action_names_the_row_it_writes(db, key):
    """lock_rows goes by `writes`: an action that wrote another row would lock it too late."""
    action = catalog.ACTIONS[key]
    if key in NOT_ROWS:
        assert action.writes is None
        return
    move, asset, row = await _on_move(db)
    crate = Container(name="crate-1")
    row.destination_rack = "R9"
    db.add_all([crate, _rule("One", status="racked", actions=((key, PARAMS.get(key, {})),))])
    await db.flush()
    db.add(ContainerAsset(container_id=crate.id, asset_id=asset.id))
    await db.commit()
    things = {"asset": asset, "initiative_asset": row, "container": crate}
    xmin = "SELECT xmin::text FROM {} WHERE id = :id"

    async def versions() -> dict:
        """The transaction that last wrote each row."""
        async with get_sessionmaker()() as s:
            return {name: await s.scalar(text(xmin.format(type(thing).__tablename__)),
                                         {"id": thing.id})
                    for name, thing in things.items()}

    asset.last_seen_at = datetime.now(UTC)      # so the scan itself leaves the asset alone
    await db.commit()
    before = await versions()
    raw_id = await _scan(db, "SN-1", "racked", _at(9), move=move, location="Dock")
    assert await _process(raw_id) == "matched"
    assert await _outcomes(ProcessedScan.raw_scan_id == raw_id) == [(key, True, None)]
    after = await versions()
    assert {name for name in things if after[name] != before[name]} == {action.writes}
