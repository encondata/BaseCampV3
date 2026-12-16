"""Engine orchestration: trigger selection, priority order, AND
conditions, execution logging (met and not-met), per-action skips,
NULL-status short-circuit, active-initiative resolution, cache TTL,
and RuleExecutionError wrapping."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from serversherpa.db.models import (
    Asset, Container, ContainerAsset, Initiative, InitiativeAsset,
    NotificationEvent, Person, ProcessedScan, ScanReprocessJob, StatusRuleNotified, StatusRule, StatusRuleAction, StatusRuleCondition,
    StatusRuleExecution,
)
from serversherpa.status_rules import engine
from serversherpa.status_rules.engine import (
    RuleExecutionError, _build_context, apply_rules, invalidate_cache,
)


@pytest.fixture(autouse=True)
def _fresh_cache():
    invalidate_cache()
    yield
    invalidate_cache()


def _rule(name, *, status="rfid_4_into_cage", match="asset", priority=10,
          enabled=True, actions=(), conditions=()):
    r = StatusRule(name=name, trigger_status=status,
                   trigger_match_type=match, priority=priority,
                   enabled=enabled)
    for i, (atype, params) in enumerate(actions, 1):
        r.actions.append(StatusRuleAction(position=i, action_type=atype,
                                          params=params))
    for i, (f, op, v) in enumerate(conditions, 1):
        r.conditions.append(StatusRuleCondition(position=i, field=f,
                                                operator=op, value=v))
    return r


async def _asset_scan(db, asset, *, status="rfid_4_into_cage",
                      device="dock-1", initiative_id=None):
    s = ProcessedScan(scanned_value="V", scan_type="rfid", status=status,
                      scanned_at=datetime.now(UTC),
                      processed_at=datetime.now(UTC), device_id=device,
                      match_type="asset", asset_id=asset.id,
                      initiative_id=initiative_id)
    db.add(s)
    await db.flush()
    return s


async def test_matching_rule_fires_and_logs(db):
    a = Asset(status="unknown")
    db.add(a)
    db.add(_rule("Cage", actions=(
        ("set_asset_status", {"status": "rfid_4_into_cage"}),)))
    await db.flush()
    scan = await _asset_scan(db, a)

    n = await apply_rules(db, scan)
    await db.commit()

    assert n == 1
    assert a.status == "rfid_4_into_cage"
    ex = (await db.scalars(select(StatusRuleExecution))).one()
    assert ex.conditions_met is True
    assert ex.processed_scan_id == scan.id
    assert ex.actions_applied[1:] == [
        {"action_type": "set_asset_status", "applied": True}]


async def test_null_status_and_wrong_trigger_skip_engine(db):
    a = Asset()
    db.add(a)
    db.add(_rule("Cage", actions=(
        ("set_asset_status", {"status": "rfid_4_into_cage"}),)))
    db.add(_rule("Other status", status="rfid_1_cage_exit", actions=(
        ("set_asset_status", {"status": "rfid_1_cage_exit"}),)))
    db.add(_rule("Container trigger", match="container", actions=(
        ("set_container_status", {"status": "available"}),)))
    await db.flush()
    bare = await _asset_scan(db, a, status=None)
    assert await apply_rules(db, bare) == 0

    scan = await _asset_scan(db, a)
    invalidate_cache()
    assert await apply_rules(db, scan) == 1     # only "Cage"


async def test_disabled_rule_does_not_fire(db):
    a = Asset()
    db.add(a)
    db.add(_rule("Off", enabled=False, actions=(
        ("set_asset_status", {"status": "rfid_4_into_cage"}),)))
    await db.flush()
    scan = await _asset_scan(db, a)
    assert await apply_rules(db, scan) == 0


async def test_priority_orders_execution(db):
    a = Asset(status="unknown")
    db.add(a)
    db.add(_rule("Second", priority=20, actions=(
        ("set_asset_status", {"status": "rfid_10_dock_to_truck"}),)))
    db.add(_rule("First", priority=5, actions=(
        ("set_asset_status", {"status": "rfid_1_cage_exit"}),)))
    await db.flush()
    scan = await _asset_scan(db, a)
    assert await apply_rules(db, scan) == 2
    assert a.status == "rfid_10_dock_to_truck"   # later priority wins last write


async def test_failed_condition_logs_but_skips_actions(db):
    a = Asset(status="unknown")
    db.add(a)
    db.add(_rule("Gated", conditions=(("scan.device_id", "equals", "dock-9"),),
                 actions=(("set_asset_status",
                           {"status": "rfid_4_into_cage"}),)))
    await db.flush()
    scan = await _asset_scan(db, a, device="dock-1")
    assert await apply_rules(db, scan) == 1
    assert a.status == "unknown"
    ex = (await db.scalars(select(StatusRuleExecution))).one()
    assert ex.conditions_met is False
    assert ex.actions_applied[1:] == []


async def test_active_initiative_resolved_for_asset_match(db):
    a = Asset()
    db.add(a)
    live = Initiative(name="Live", initiative_type="move",
                      status="in_progress",
                      scheduled_start=datetime.now(UTC))
    stale = Initiative(name="Planned", initiative_type="move",
                       status="planned")
    archived = Initiative(name="Archived", initiative_type="move",
                          status="in_progress",
                          archived_at=datetime.now(UTC),
                          scheduled_start=datetime.now(UTC))
    db.add_all([live, stale, archived])
    await db.flush()
    db.add(InitiativeAsset(initiative_id=live.id, asset_id=a.id,
                           status="loaded_in_system"))
    db.add(InitiativeAsset(initiative_id=stale.id, asset_id=a.id,
                           status="loaded_in_system"))
    db.add(InitiativeAsset(initiative_id=archived.id, asset_id=a.id,
                           status="loaded_in_system"))
    db.add(_rule("Roster", actions=(
        ("set_initiative_asset_status", {"status": "rfid_4_into_cage"}),)))
    await db.flush()
    scan = await _asset_scan(db, a)
    assert await apply_rules(db, scan) == 1
    rows = (await db.scalars(select(InitiativeAsset).where(
        InitiativeAsset.initiative_id == live.id))).one()
    assert rows.status == "rfid_4_into_cage"
    archived_rows = (await db.scalars(select(InitiativeAsset).where(
        InitiativeAsset.initiative_id == archived.id))).one()
    assert archived_rows.status == "loaded_in_system"


async def test_missing_context_action_is_recorded_skip(db):
    a = Asset()
    db.add(a)
    db.add(_rule("Roster only", actions=(
        ("set_initiative_asset_status", {"status": "rfid_4_into_cage"}),)))
    await db.flush()
    scan = await _asset_scan(db, a)
    assert await apply_rules(db, scan) == 1
    ex = (await db.scalars(select(StatusRuleExecution))).one()
    assert ex.actions_applied[1:] == [
        {"action_type": "set_initiative_asset_status", "applied": False,
         "reason": "no_active_initiative"}]


async def test_action_error_raises_rule_execution_error(db):
    a = Asset()
    db.add(a)
    db.add(_rule("Boom", actions=(
        ("set_asset_status", {"status": "not-a-real-status-key"}),)))
    await db.flush()
    scan = await _asset_scan(db, a)
    with pytest.raises(RuleExecutionError) as err:
        await apply_rules(db, scan)
        await db.commit()     # FK fires at flush inside apply_rules or here
    assert err.value.rule_name == "Boom"


async def test_cache_serves_stale_until_ttl(db, monkeypatch):
    a = Asset()
    db.add(a)
    await db.flush()
    scan = await _asset_scan(db, a)
    assert await apply_rules(db, scan) == 0     # cache now holds "no rules"

    db.add(_rule("New", actions=(
        ("set_asset_status", {"status": "rfid_4_into_cage"}),)))
    await db.flush()
    assert await apply_rules(db, scan) == 0     # still cached

    monkeypatch.setattr(engine, "RULE_CACHE_SECONDS", 0)
    assert await apply_rules(db, scan) == 1


async def test_asset_context_resolves_containing_container(db):
    a = Asset()
    c = Container(name="crate-7")
    db.add_all([a, c])
    await db.flush()
    db.add(ContainerAsset(container_id=c.id, asset_id=a.id))
    db.add(_rule("Pack location", status="rfid_4_into_cage", actions=(
        ("set_asset_location_from_container", {}),)))
    await db.flush()
    scan = await _asset_scan(db, a)
    assert await apply_rules(db, scan) == 1
    assert a.location_detail == "crate-7"


async def test_asset_context_without_container_skips(db):
    a = Asset()
    db.add(a)
    db.add(_rule("Pack location", status="rfid_4_into_cage", actions=(
        ("set_asset_location_from_container", {}),)))
    await db.flush()
    scan = await _asset_scan(db, a)
    assert await apply_rules(db, scan) == 1
    ex = (await db.scalars(select(StatusRuleExecution))).one()
    assert ex.actions_applied[1:] == [
        {"action_type": "set_asset_location_from_container",
         "applied": False, "reason": "not_in_container"}]


async def test_explicit_initiative_asset_overrides_in_progress_lookup(db):
    a = Asset(status="unknown")
    live = Initiative(name="Live", initiative_type="move", status="in_progress")
    planned = Initiative(name="Planned", initiative_type="move", status="planned")
    db.add_all([a, live, planned])
    await db.flush()
    on_live = InitiativeAsset(initiative_id=live.id, asset_id=a.id,
                              status="loaded_in_system")
    on_planned = InitiativeAsset(initiative_id=planned.id, asset_id=a.id,
                                 status="loaded_in_system")
    db.add_all([on_live, on_planned])
    await db.flush()
    scan = await _asset_scan(db, a)

    # default: the engine picks the in-progress initiative
    ctx = await _build_context(db, scan)
    assert ctx.initiative.id == live.id
    assert ctx.initiative_asset.id == on_live.id

    # explicit: the caller's row wins, even though it isn't in progress
    ctx = await _build_context(db, scan, initiative_asset=on_planned)
    assert ctx.initiative.id == planned.id
    assert ctx.initiative_asset.id == on_planned.id


async def test_apply_rules_acts_on_the_explicit_initiative_asset(db):
    a = Asset(status="unknown")
    live = Initiative(name="Live", initiative_type="move", status="in_progress")
    planned = Initiative(name="Planned", initiative_type="move", status="planned")
    db.add_all([a, live, planned])
    await db.flush()
    on_live = InitiativeAsset(initiative_id=live.id, asset_id=a.id,
                              status="loaded_in_system")
    on_planned = InitiativeAsset(initiative_id=planned.id, asset_id=a.id,
                                 status="loaded_in_system")
    db.add_all([on_live, on_planned])
    db.add(_rule("Mark move row", actions=(
        ("set_initiative_asset_status", {"status": "in_transit"}),)))
    await db.flush()
    scan = await _asset_scan(db, a)

    n = await apply_rules(db, scan, initiative_asset=on_planned)
    await db.commit()
    assert n == 1
    assert on_planned.status == "in_transit"
    assert on_live.status == "loaded_in_system"      # untouched


async def test_every_execution_logs_what_the_scan_matched(db):
    a = Asset(status="unknown", name="lvn-c1n07", serial_number="FJ67144",
              legacy_id=100222, rfid_tag="000000000000000000100222")
    db.add(a)
    db.add(_rule("Cage", actions=(
        ("set_asset_status", {"status": "rfid_4_into_cage"}),)))
    db.add(_rule("Unmet", priority=20, conditions=(
        ("scan.device_id", "equals", "nowhere"),)))
    await db.flush()
    scan = await _asset_scan(db, a)

    assert await apply_rules(db, scan, matched_on="rfid_tag") == 2
    entries = [ex.actions_applied[0] for ex in await db.scalars(
        select(StatusRuleExecution).order_by(StatusRuleExecution.id))]
    expected = {"match": {
        "match_type": "asset", "matched_on": "rfid_tag", "scan_type": "rfid",
        "scanned_value": "V", "id": str(a.id), "name": "lvn-c1n07",
        "serial_number": "FJ67144", "asset_id": "100222",
        "rfid_tag": "000000000000000000100222"}}
    # a rule whose conditions weren't met still records the match
    assert entries == [expected, expected]


async def test_container_match_logs_the_container(db):
    c = Container(name="Crate 9", rfid_tag="E280AAA")
    db.add(c)
    db.add(_rule("Crate", match="container", actions=()))
    await db.flush()
    scan = ProcessedScan(scanned_value="E280AAA", scan_type="rfid",
                         status="rfid_4_into_cage", scanned_at=datetime.now(UTC),
                         processed_at=datetime.now(UTC), match_type="container",
                         container_id=c.id)
    db.add(scan)
    await db.flush()

    assert await apply_rules(db, scan, matched_on="rfid_tag") == 1
    ex = (await db.scalars(select(StatusRuleExecution))).one()
    assert ex.actions_applied == [{"match": {
        "match_type": "container", "matched_on": "rfid_tag", "scan_type": "rfid",
        "scanned_value": "E280AAA", "id": str(c.id), "name": "Crate 9",
        "rfid_tag": "E280AAA"}}]


async def _two_moves(db, *, named_status="planned", named_archived=False,
                     on_named=True):
    a = Asset(status="unknown")
    named = Initiative(name="Named", initiative_type="move",
                       status=named_status,
                       archived_at=datetime.now(UTC) if named_archived else None)
    live = Initiative(name="Live", initiative_type="move",
                      status="in_progress", scheduled_start=datetime.now(UTC))
    db.add_all([a, named, live])
    await db.flush()
    n_row = InitiativeAsset(initiative_id=named.id, asset_id=a.id,
                            status="loaded_in_system") if on_named else None
    l_row = InitiativeAsset(initiative_id=live.id, asset_id=a.id,
                            status="loaded_in_system")
    db.add_all([r for r in (n_row, l_row) if r is not None])
    db.add(_rule("Roster", actions=(
        ("set_initiative_asset_status", {"status": "rfid_4_into_cage"}),)))
    await db.flush()
    return a, named, n_row, l_row


async def test_scan_naming_a_planned_move_updates_that_move(db):
    a, p, p_row, l_row = await _two_moves(db)
    scan = await _asset_scan(db, a, initiative_id=p.id)
    assert await apply_rules(db, scan) == 1
    assert p_row.status == "rfid_4_into_cage"
    assert l_row.status == "loaded_in_system"


async def test_scan_naming_a_move_the_asset_is_not_on_skips(db):
    a, o, _, l_row = await _two_moves(db, on_named=False)
    scan = await _asset_scan(db, a, initiative_id=o.id)
    await apply_rules(db, scan)
    ex = (await db.scalars(select(StatusRuleExecution))).one()
    assert ex.actions_applied[1:] == [
        {"action_type": "set_initiative_asset_status",
         "applied": False, "reason": "asset_not_on_scan_move"}]
    assert l_row.status == "loaded_in_system"


async def test_scan_naming_no_move_still_guesses_in_progress(db):
    a, _, n_row, l_row = await _two_moves(db)
    scan = await _asset_scan(db, a)
    assert await apply_rules(db, scan) == 1
    assert l_row.status == "rfid_4_into_cage"
    assert n_row.status == "loaded_in_system"


async def test_named_move_ignores_archived_and_status(db):
    a, o, o_row, l_row = await _two_moves(
        db, named_status="on_hold", named_archived=True)
    scan = await _asset_scan(db, a, initiative_id=o.id)
    assert await apply_rules(db, scan) == 1
    assert o_row.status == "rfid_4_into_cage"
    assert l_row.status == "loaded_in_system"


async def _notify_rule_scan(db):
    """A rule that notifies one person, then sets the asset's status, and a
    scan it matches."""
    asset = Asset(serial_number="SN-R", status="unknown")
    person = Person(first_name="Person", last_name="R")
    db.add_all([asset, person])
    await db.flush()
    db.add(_rule("Rule R", actions=(
        ("notify", {"people": [str(person.id)], "groups": [],
                    "watchers": False}),
        ("set_asset_status", {"status": "rfid_4_into_cage"}))))
    await db.flush()
    scan = await _asset_scan(db, asset)
    return asset, scan


async def test_reprocess_does_not_send_notifications(db):
    initiative = Initiative(name="Move R", initiative_type="move",
                            status="in_progress")
    db.add(initiative)
    await db.flush()
    job = ScanReprocessJob(initiative_id=initiative.id, mode="apply")
    db.add(job)
    await db.flush()
    asset, scan = await _notify_rule_scan(db)

    await apply_rules(db, scan, reprocess_job_id=job.id)
    await db.commit()

    ex = (await db.scalars(select(StatusRuleExecution))).one()
    assert ex.reprocess_job_id == job.id
    assert ex.actions_applied[1:] == [
        {"action_type": "notify", "applied": False,
         "reason": "not_sent_on_reprocess"},
        {"action_type": "set_asset_status", "applied": True}]
    assert await db.scalar(
        select(func.count()).select_from(NotificationEvent)) == 0
    assert await db.scalar(
        select(func.count()).select_from(StatusRuleNotified)) == 0


async def test_live_scan_execution_has_no_reprocess_job(db):
    asset, scan = await _notify_rule_scan(db)
    await apply_rules(db, scan)
    await db.commit()
    ex = (await db.scalars(select(StatusRuleExecution))).one()
    assert ex.reprocess_job_id is None
    assert await db.scalar(
        select(func.count()).select_from(NotificationEvent)) == 1
