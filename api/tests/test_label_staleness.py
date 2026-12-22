"""Labels that no longer match their server (labels/generate/staleness.py):
a label is out of date when a value it was printed from is different now,
or when it is from an earlier version of its template. It is worked out
when labels are read, so these tests change a server, a crate, a move or a
template the way a person does (the API's routes) and read the labels back
through the bundle, the generated list and the preview.

Most run twice: once on a label builder template (its field values), once
on an older code template (the placeholder catalog)."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import event, select

from serversherpa.db.engine import get_engine, get_sessionmaker
from serversherpa.db.models import (
    Asset,
    AssetModel,
    Container,
    GeneratedLabel,
    Initiative,
    InitiativeAsset,
    LabelGenerationRun,
    LabelTemplate,
    LabelVocab,
    ProcessedScan,
    RawScan,
    Site,
    StatusRule,
    StatusRuleAction,
)
from serversherpa.labels import templates_tree
from serversherpa.labels.generate.runner import process_run
from serversherpa.labels.generate.staleness import SCAN_FIELDS, out_of_date_ids, values_differ
from serversherpa.scans import worker as scan_worker
from serversherpa.status_rules.engine import invalidate_cache
from tests.test_status_values_write import _make

both_kinds = pytest.mark.parametrize("kind", ["builder", "older"])

# the same value under each kind's own name for it
TOKENS = {
    "asset_id": "asset_id", "asset_name": "asset_name", "make_model": "make_model",
    "destination_rack": "destination_raw", "destination_ru": "destination_ru",
    "move_date": "move_date", "container_name": "container_name",
}
SERVER_FIELDS = ("asset_id", "asset_name", "make_model", "destination_rack", "destination_ru")


# ── seeding ──────────────────────────────────────────────────────────


def _design(fields) -> dict:
    return {"schema": 2, "size": {"w": 4, "h": 2}, "elements": [
        {"id": f"f{i}", "type": "field", "field": name, "x": 0.1, "y": 0.1 + i * 0.25,
         "w": 3.5, "h": 0.2, "rotation": 0, "display": "text",
         "font": {"family": "roboto", "weight": "regular"}, "sizePt": 12,
         "baselineIn": 0.15, "align": "left"}
        for i, name in enumerate(fields)]}


async def _template(db, kind, *, label_type="top", fields=SERVER_FIELDS, rules=None):
    """An active template for any site that prints `fields` at 203 DPI."""
    if kind == "builder":
        parent = await templates_tree.create_parent(
            db, name=f"Builder {uuid.uuid4().hex[:6]}", description="", label_type=label_type,
            size_key="4x2", language_key="zpl", design=_design(fields), samples={},
            site_ids=[], actor_id=None)
        await db.commit()
        return next(c for c in await templates_tree.children_of(db, parent)
                    if c.dpi_key == "203")
    template = LabelTemplate(
        name=f"older-{uuid.uuid4()}", label_type=label_type, size_key="4x2", dpi_key="203",
        language_key="zpl", kind="code", generation_rules=rules or {},
        code="|".join(f"{{{TOKENS.get(name, name)}}}" for name in fields))
    db.add(template)
    await db.commit()
    return template


async def _move(db, *, servers=2, crates=0):
    """A move with `servers` servers on it (racks B1, B2, ...) and `crates`
    crates: (move, its roster rows, its crates)."""
    origin, destination = Site(name="NAP7"), Site(name="NAP11")
    model = AssetModel(make="Cisco", model=f"Nexus {uuid.uuid4().hex[:6]}")
    db.add_all([origin, destination, model])
    await db.flush()
    move = Initiative(
        name="NAP11 Migration", initiative_type="move", status="planned",
        origin_site_id=origin.id, destination_site_id=destination.id,
        scheduled_start=datetime(2026, 9, 15, 18, 0, tzinfo=UTC))
    assets = [Asset(legacy_id=9000 + i, name=f"server-{i}", serial_number=f"SN-{i}",
                    model_id=model.id) for i in range(1, servers + 1)]
    containers = [Container(name=f"crate-{i}") for i in range(1, crates + 1)]
    db.add_all([move, *assets, *containers])
    await db.flush()
    rows = [InitiativeAsset(
        initiative_id=move.id, asset_id=a.id, source_rack=f"A{i}", source_ru=Decimal(i),
        destination_rack=f"B{i}", destination_ru=Decimal(20 + i))
        for i, a in enumerate(assets, start=1)]
    for container in containers:
        container.initiative_id = move.id
    db.add_all(rows)
    await db.commit()
    return move, rows, containers


async def _generate(db, move, requested_by, *label_types, dpi_key="203"):
    """One run of the label worker, to the end."""
    run = LabelGenerationRun(
        initiative_id=move.id, label_types=list(label_types or ("top",)),
        requested_by=requested_by.id, status="running", dpi_key=dpi_key)
    db.add(run)
    await db.commit()
    async with get_sessionmaker()() as session:
        claimed = await session.get(LabelGenerationRun, run.id)
        assert await process_run(session, claimed, sessionmaker=get_sessionmaker()) == "completed"
    await db.refresh(run)
    assert run.errors == 0, run.error_details
    return run


async def _bundle(client, hdrs, move, label_type="top", *, url="/labels/generated/bundle"):
    """{entity id: its label} from a bundle route."""
    resp = await client.get(f"{url}?initiative_id={move.id}&label_type={label_type}",
                            headers=hdrs)
    assert resp.status_code == 200, resp.text
    return {uuid.UUID(item["entity_id"]): item for item in resp.json()["labels"]}


async def _stale(client, hdrs, move, label_type="top") -> set[uuid.UUID]:
    return {entity_id for entity_id, item in
            (await _bundle(client, hdrs, move, label_type)).items() if item["stale"]}


async def _preview(client, hdrs, move, label_type="top") -> tuple[int, int]:
    resp = await client.get(f"/labels/generate/preview?initiative_id={move.id}&dpi_key=203",
                            headers=hdrs)
    assert resp.status_code == 200, resp.text
    found = next(t for t in resp.json()["types"] if t["key"] == label_type)
    return found["current"], found["stale"]


async def _patch(client, hdrs, url, **body):
    resp = await client.patch(url, headers=hdrs, json=body)
    assert resp.status_code == 200, resp.text


@pytest.fixture
async def hdrs(client, db, seeded_user):
    return await _make(db, client, "admin", "stale-labels@test.example.com")


@pytest.fixture
async def designer(client, db, seeded_user):
    """Templates are a super admin's to change."""
    return await _make(db, client, "super_admin", "stale-designer@test.example.com")


# ── values_differ ────────────────────────────────────────────────────


def test_only_the_stored_values_are_compared():
    assert not values_differ({"asset_id": "1"}, {"asset_id": "1", "asset_name": "new"})
    assert values_differ({"asset_id": "1"}, {"asset_id": "2"})
    assert not values_differ({}, {"asset_id": "2"})


def test_what_a_scan_changes_is_skipped():
    assert SCAN_FIELDS == {"asset_status", "roster_status", "location_detail",
                           "container_status"}
    for key in SCAN_FIELDS:
        assert not values_differ({key: "before"}, {key: "after"})


def test_a_missing_from_to_column_is_blank_and_any_other_missing_value_is_ignored():
    assert values_differ({"ft:Cable": "blue"}, {})
    assert not values_differ({"ft:Cable": ""}, {})
    # a placeholder that was switched off, not a change to the server
    assert not values_differ({"move_date": "09/15/2026"}, {})


# ── a change to the server ───────────────────────────────────────────


@both_kinds
async def test_changing_the_rack_marks_the_label_out_of_date(client, db, seeded_user, hdrs, kind):
    move, (first, second), _ = await _move(db)
    await _template(db, kind)
    await _generate(db, move, seeded_user)
    assert await _stale(client, hdrs, move) == set()

    await _patch(client, hdrs, f"/initiatives/assets/{first.id}", destination_rack="C9")

    assert await _stale(client, hdrs, move) == {first.asset_id}
    rows = (await client.get(f"/labels/generated?initiative_id={move.id}", headers=hdrs)).json()
    assert {(r["entity_id"], r["stale"]) for r in rows} == {
        (str(first.asset_id), True), (str(second.asset_id), False)}

    # back to the rack the label was printed with: the label is right again
    await _patch(client, hdrs, f"/initiatives/assets/{first.id}", destination_rack="B1")
    assert await _stale(client, hdrs, move) == set()


@both_kinds
async def test_generating_again_replaces_it(client, db, seeded_user, hdrs, kind):
    move, (first, second), _ = await _move(db)
    await _template(db, kind)
    await _generate(db, move, seeded_user)
    before = await _bundle(client, hdrs, move)
    assert "B1" in before[first.asset_id]["code"]
    await _patch(client, hdrs, f"/initiatives/assets/{first.id}", destination_rack="C9")

    run = await _generate(db, move, seeded_user)

    assert (run.generated, run.skipped) == (1, 1)
    after = await _bundle(client, hdrs, move)
    assert "C9" in after[first.asset_id]["code"] and "B1" not in after[first.asset_id]["code"]
    assert after[second.asset_id] == before[second.asset_id]
    assert not any(item["stale"] for item in after.values())


@both_kinds
async def test_generating_again_skips_unchanged_labels(client, db, seeded_user, hdrs, kind):
    move, _, _ = await _move(db, servers=3)
    await _template(db, kind)
    await _generate(db, move, seeded_user)
    before = await _bundle(client, hdrs, move)

    run = await _generate(db, move, seeded_user)

    assert (run.generated, run.skipped) == (0, 3)
    assert await _bundle(client, hdrs, move) == before


@both_kinds
async def test_renaming_the_server_and_changing_the_ru_count_too(
        client, db, seeded_user, hdrs, kind):
    move, (first, second, _third), _ = await _move(db, servers=3)
    await _template(db, kind)
    await _generate(db, move, seeded_user)

    await _patch(client, hdrs, f"/assets/{first.asset_id}", name="renamed")
    await _patch(client, hdrs, f"/initiatives/assets/{second.id}", destination_ru="7")

    assert await _stale(client, hdrs, move) == {first.asset_id, second.asset_id}
    assert (await _generate(db, move, seeded_user)).generated == 2
    assert await _stale(client, hdrs, move) == set()


@both_kinds
async def test_a_value_the_label_does_not_print_is_not_a_change(
        client, db, seeded_user, hdrs, kind):
    """An older template's label stores the whole placeholder catalog; only
    what its template prints counts."""
    move, (first, _), _ = await _move(db)
    await _template(db, kind, fields=("asset_id", "asset_name"))
    await _generate(db, move, seeded_user)

    await _patch(client, hdrs, f"/initiatives/assets/{first.id}", destination_rack="C9")

    assert await _stale(client, hdrs, move) == set()
    assert (await _generate(db, move, seeded_user)).skipped == 2


async def test_an_older_label_that_prints_part_of_the_rack(client, db, seeded_user, hdrs):
    """A template's rules split the location into named parts. A rack that no
    longer has the printed part is a change, though the part is now unset."""
    move, (first, second), _ = await _move(db)
    first.destination_rack = second.destination_rack = "NAP11.R04"
    await db.commit()
    await _template(db, "older", fields=("asset_id", "row"),
                    rules={"destination": {"2": "row"}})
    await _generate(db, move, seeded_user)
    assert (await _bundle(client, hdrs, move))[first.asset_id]["code"] == "9001|R04"

    await _patch(client, hdrs, f"/initiatives/assets/{first.id}", destination_rack="NAP11")

    assert await _stale(client, hdrs, move) == {first.asset_id}


async def test_another_part_of_the_rack_is_not_a_change(client, db, seeded_user, hdrs):
    """Only the parts the template prints count, not the whole rack."""
    move, (first, second), _ = await _move(db)
    first.destination_rack = second.destination_rack = "NAP11.R04"
    await db.commit()
    await _template(db, "older", fields=("asset_id", "row"),
                    rules={"destination": {"2": "row"}})
    await _generate(db, move, seeded_user)

    await _patch(client, hdrs, f"/initiatives/assets/{first.id}", destination_rack="NAP12.R04")

    assert await _stale(client, hdrs, move) == set()
    assert (await _generate(db, move, seeded_user)).generated == 0


async def test_a_printed_part_that_goes_shows_past_a_length_limit(
        client, db, seeded_user, hdrs):
    """The limit cuts the whole rack to the same text before and after: the
    printed part is what is gone. A part that comes back is a change too."""
    move, (first, second), _ = await _move(db)
    first.destination_rack = second.destination_rack = "NAP11.R04"
    await db.commit()
    await _template(db, "older", fields=("asset_id", "row"), rules={
        "destination": {"2": "row"}, "length_limits": {"destination_raw": 5}})
    await _generate(db, move, seeded_user)

    for rack, printed in (("NAP11", "9001|"), ("NAP11.R05", "9001|R05")):
        await _patch(client, hdrs, f"/initiatives/assets/{first.id}", destination_rack=rack)
        assert await _stale(client, hdrs, move) == {first.asset_id}
        run = await _generate(db, move, seeded_user)
        assert (run.generated, run.skipped) == (1, 1)
        assert (await _bundle(client, hdrs, move))[first.asset_id]["code"] == printed
        assert await _stale(client, hdrs, move) == set()


async def test_a_from_to_column_that_goes_or_comes(client, db, seeded_user, hdrs):
    """A From-To column the label places counts as blank on a row that does
    not have it, both when the label is generated and when it is read."""
    move, (first, second), _ = await _move(db)
    first.raw_ft = {"Cable": "blue"}
    second.raw_ft = {}
    await db.commit()
    await _template(db, "builder", fields=("asset_id", "ft:Cable"))
    await _generate(db, move, seeded_user)
    assert await _stale(client, hdrs, move) == set()

    first.raw_ft = {"Cable": "red"}
    await db.commit()
    assert await _stale(client, hdrs, move) == {first.asset_id}
    first.raw_ft = {"Other": "blue"}
    second.raw_ft = {"Cable": "green"}
    await db.commit()
    assert await _stale(client, hdrs, move) == {first.asset_id, second.asset_id}

    assert (await _generate(db, move, seeded_user)).generated == 2
    assert await _stale(client, hdrs, move) == set()


async def test_a_from_to_column_the_label_never_stored(client, db, seeded_user, hdrs):
    """A label generated before a missing From-To column was stored as blank
    has no key for it. It printed blank, so a value that arrives later is a
    change."""
    move, (first, _), _ = await _move(db)
    await _template(db, "builder", fields=("asset_id", "ft:Cable"))
    await _generate(db, move, seeded_user)
    for label in (await db.scalars(select(GeneratedLabel))).all():
        label.values = {"asset_id": label.values["asset_id"]}
    await db.commit()
    assert await _stale(client, hdrs, move) == set()
    assert (await _generate(db, move, seeded_user)).generated == 0

    first.raw_ft = {"Cable": "blue"}
    await db.commit()

    assert await _stale(client, hdrs, move) == {first.asset_id}
    assert (await _generate(db, move, seeded_user)).generated == 1
    assert "blue" in (await _bundle(client, hdrs, move))[first.asset_id]["code"]
    assert await _stale(client, hdrs, move) == set()


# ── a change to the template ─────────────────────────────────────────


async def test_a_limited_value_that_changes_after_a_template_edit(
        client, db, seeded_user, hdrs, designer):
    """An edit that has nothing to do with the values, then a new name and a
    new rack, both under a length limit."""
    move, (first, second), _ = await _move(db)
    template = await _template(
        db, "older", fields=("asset_name", "destination_rack"),
        rules={"length_limits": {"asset_name": 20, "destination_raw": 20}})
    await _generate(db, move, seeded_user)

    await _patch(client, designer, f"/labels/templates/{template.id}", description="Racks")
    await _patch(client, hdrs, f"/assets/{first.asset_id}", name="renamed")
    await _patch(client, hdrs, f"/initiatives/assets/{first.id}", destination_rack="C9")

    assert await _stale(client, hdrs, move) == {first.asset_id, second.asset_id}
    assert await _preview(client, hdrs, move) == (0, 2)
    assert (await _generate(db, move, seeded_user)).generated == 2
    assert (await _bundle(client, hdrs, move))[first.asset_id]["code"] == "renamed|C9"
    assert await _stale(client, hdrs, move) == set()
    assert await _preview(client, hdrs, move) == (2, 0)


@both_kinds
async def test_an_edited_template_marks_its_labels(
        client, db, seeded_user, hdrs, designer, kind):
    """A new version of the template, no server changed: every label it
    printed is from an earlier one, whatever the edit was. A rename is
    enough for an older template. A builder template's design is what gives
    its DPI versions a new version (the test below has its rename)."""
    move, (first, second), _ = await _move(db)
    template = await _template(db, kind)
    top = f"/labels/templates/{template.parent_id or template.id}"
    await _generate(db, move, seeded_user)
    if kind == "builder":
        await _patch(client, designer, top, design=_design(("asset_id",)))
    else:
        assert (await client.post(f"{top}/deactivate", headers=designer)).status_code == 204
        await _patch(client, designer, top, name="Renamed")
        assert (await client.post(f"{top}/activate", headers=designer)).status_code == 200

    both = {first.asset_id, second.asset_id}
    assert await _stale(client, hdrs, move) == both
    kiosk = await _bundle(client, hdrs, move, url="/kiosk/labels/bundle")
    assert {entity_id for entity_id, item in kiosk.items() if item["stale"]} == both
    rows = (await client.get(f"/labels/generated?initiative_id={move.id}", headers=hdrs)).json()
    assert [r["stale"] for r in rows] == [True, True]
    assert await _preview(client, hdrs, move) == (0, 2)

    run = await _generate(db, move, seeded_user)

    assert (run.generated, run.skipped) == (2, 0)
    assert await _stale(client, hdrs, move) == set()
    assert await _preview(client, hdrs, move) == (2, 0)


async def test_renaming_a_builder_template_changes_no_label(
        client, db, seeded_user, hdrs, designer):
    """The name prints nowhere, and the rename is a version of the parent
    alone (templates_tree.record_rename): the DPI version that printed the
    labels is the same one."""
    move, _, _ = await _move(db)
    child = await _template(db, "builder")
    top = f"/labels/templates/{child.parent_id}"
    await _generate(db, move, seeded_user)

    assert (await client.post(f"{top}/deactivate", headers=designer)).status_code == 204
    await _patch(client, designer, top, name="Renamed")
    assert (await client.post(f"{top}/activate", headers=designer)).status_code == 200

    await db.refresh(child)
    assert child.name == "Renamed · 203"
    assert await _stale(client, hdrs, move) == set()
    assert (await _generate(db, move, seeded_user)).generated == 0


async def _in_both_bundles(client, hdrs, move) -> set[uuid.UUID]:
    """The out-of-date labels, which the portal and the kiosk must agree on."""
    portal = await _bundle(client, hdrs, move)
    kiosk = await _bundle(client, hdrs, move, url="/kiosk/labels/bundle")
    assert {k: v["stale"] for k, v in kiosk.items()} == {k: v["stale"] for k, v in portal.items()}
    return {entity_id for entity_id, item in portal.items() if item["stale"]}


async def _another_template_clears_them(client, db, seeded_user, hdrs, move, kind):
    """The labels' own template is off; another one of the type is active."""
    await _template(db, kind)
    run = await _generate(db, move, seeded_user)
    assert (run.generated, run.skipped) == (2, 0)
    assert await _in_both_bundles(client, hdrs, move) == set()
    assert await _preview(client, hdrs, move) == (2, 0)
    assert (await _generate(db, move, seeded_user)).skipped == 2


@pytest.mark.parametrize(("kind", "edit"), [
    ("older", {"name": "Rack label OLD"}),
    ("builder", {"design": _design(("asset_id", "destination_rack"))}),
    ("builder", {"size_key": "6x4"}),
], ids=["older renamed", "builder redesigned", "builder resized"])
async def test_a_template_edited_while_it_is_off_marks_its_labels(
        client, db, seeded_user, hdrs, designer, kind, edit):
    """The portal renames and resizes a template only while it is off. No
    run can use it then, but its labels still print, so a server that moved
    has to show."""
    move, (first, second), _ = await _move(db)
    template = await _template(db, kind)
    await _generate(db, move, seeded_user)
    top = f"/labels/templates/{template.parent_id or template.id}"
    assert (await client.post(f"{top}/deactivate", headers=designer)).status_code == 204
    await _patch(client, designer, top, **edit)
    await _patch(client, hdrs, f"/initiatives/assets/{first.id}", destination_rack="C9")

    assert "B1" in (await _bundle(client, hdrs, move))[first.asset_id]["code"]
    assert await _in_both_bundles(client, hdrs, move) == {first.asset_id, second.asset_id}
    assert await _preview(client, hdrs, move) == (0, 2)

    await _another_template_clears_them(client, db, seeded_user, hdrs, move, kind)
    assert "C9" in (await _bundle(client, hdrs, move))[first.asset_id]["code"]


@pytest.mark.parametrize(("kind", "state"), [
    *((kind, state) for kind in ("builder", "older")
      for state in ("off", "another type", "type off", "DPI off")),
    ("older", "another DPI"),           # a builder's DPI version keeps its own
])
async def test_an_earlier_version_is_out_of_date_whatever_the_template_is_now(
        client, db, seeded_user, hdrs, kind, state):
    """Also when no run can use the template any more."""
    move, rows, _ = await _move(db)
    template = await _template(db, kind)
    await _generate(db, move, seeded_user)
    changed, field, value = {
        "off": (template, "is_active", False),
        "another type": (template, "label_type", "front"),
        "another DPI": (template, "dpi_key", "600"),
        "type off": (await db.get(LabelVocab, ("type", "top")), "is_active", False),
        "DPI off": (await db.get(LabelVocab, ("dpi", "203")), "is_active", False),
    }[state]
    setattr(changed, field, value)
    await db.commit()
    assert await _in_both_bundles(client, hdrs, move) == set()

    template.version += 1
    await db.commit()

    assert await _in_both_bundles(client, hdrs, move) == {row.asset_id for row in rows}


@both_kinds
async def test_a_template_turned_off_still_shows_a_changed_server(
        client, db, seeded_user, hdrs, designer, kind):
    """Turning a template off is not a new version of it, so its labels are
    still compared to their servers."""
    move, (first, _), _ = await _move(db)
    template = await _template(db, kind)
    await _generate(db, move, seeded_user)
    top = f"/labels/templates/{template.parent_id or template.id}"
    assert (await client.post(f"{top}/deactivate", headers=designer)).status_code == 204
    assert await _in_both_bundles(client, hdrs, move) == set()

    await _patch(client, hdrs, f"/initiatives/assets/{first.id}", destination_rack="C9")

    assert await _in_both_bundles(client, hdrs, move) == {first.asset_id}
    await _another_template_clears_them(client, db, seeded_user, hdrs, move, kind)
    assert "C9" in (await _bundle(client, hdrs, move))[first.asset_id]["code"]


@both_kinds
async def test_a_deleted_template_takes_its_labels_with_it(
        client, db, seeded_user, hdrs, designer, kind):
    """So no label is ever without a template, except for a request that
    read the labels just before the delete: it leaves them out."""
    move, _, _ = await _move(db)
    template = await _template(db, kind)
    top = await db.get(LabelTemplate, template.parent_id or template.id)
    await _generate(db, move, seeded_user)
    async with get_sessionmaker()() as reading:
        labels = (await reading.scalars(select(GeneratedLabel))).all()
        assert len(labels) == 2
        resp = await client.request("DELETE", f"/labels/templates/{top.id}", headers=designer,
                                    json={"typed_name": top.name})
        assert resp.status_code == 204, resp.text
        assert await out_of_date_ids(reading, labels) == set()

    assert await _bundle(client, hdrs, move) == {}
    assert await _bundle(client, hdrs, move, url="/kiosk/labels/bundle") == {}
    assert await _preview(client, hdrs, move) == (0, 0)


# ── a scan ───────────────────────────────────────────────────────────


def _rule(trigger, match_type, *actions) -> StatusRule:
    rule = StatusRule(name=f"stale {match_type}", trigger_status=trigger,
                      trigger_match_type=match_type)
    rule.actions.extend(StatusRuleAction(position=n, action_type=kind, params=params)
                        for n, (kind, params) in enumerate(actions, start=1))
    return rule


@both_kinds
async def test_a_scan_does_not_make_a_label_out_of_date(client, db, seeded_user, hdrs, kind):
    """Real scans through the matching worker, with rules that change every
    field a scan can: the statuses and the location."""
    invalidate_cache()
    move, (first, _), (crate,) = await _move(db, crates=1)
    crate.rfid_tag = "C0FFEE"
    server_fields, crate_fields = SERVER_FIELDS, ("container_name",)
    if kind == "builder":           # an older template cannot print these
        server_fields += ("asset_status", "roster_status", "location_detail")
        crate_fields += ("container_status",)
    await _template(db, kind, fields=server_fields)
    await _template(db, kind, label_type="container", fields=crate_fields)
    db.add_all([
        _rule("rfid_4_into_cage", "asset",
              ("set_asset_status", {"status": "rfid_4_into_cage"}),
              ("set_initiative_asset_status", {"status": "rfid_4_into_cage"}),
              ("set_asset_location_from_scan", {"fields": "location"})),
        _rule("rfid_4_into_cage", "container", ("set_container_status", {"status": "in_transit"})),
    ])
    await db.commit()
    await _generate(db, move, seeded_user, "top", "container")

    def scan(value):
        return RawScan(scanned_value=value, scan_type="rfid" if value == "C0FFEE" else "barcode",
                       status="rfid_4_into_cage", initiative_id=move.id,
                       location_detail="Cage 4", scanned_at=datetime.now(UTC))
    scans = [scan("SN-1"), scan("C0FFEE")]
    db.add_all(scans)
    await db.commit()
    for raw in scans:
        assert await scan_worker.process_raw_scan(get_sessionmaker(), raw.id) == "matched"
    invalidate_cache()

    async with get_sessionmaker()() as check:        # the scans did change them
        asset = await check.get(Asset, first.asset_id)
        roster_row = await check.get(InitiativeAsset, first.id)
        assert (asset.status, asset.location_detail) == ("rfid_4_into_cage", "Cage 4")
        assert roster_row.status == "rfid_4_into_cage"
        assert (await check.get(Container, crate.id)).status == "in_transit"
        assert len((await check.scalars(select(ProcessedScan))).all()) == 2
    assert await _stale(client, hdrs, move) == set()
    assert await _stale(client, hdrs, move, "container") == set()
    assert (await _generate(db, move, seeded_user, "top", "container")).generated == 0


# ── a change to the move or a crate ──────────────────────────────────


@both_kinds
async def test_moving_the_date_marks_every_label_that_prints_it(
        client, db, seeded_user, hdrs, kind):
    move, rows, (crate,) = await _move(db, crates=1)
    await _template(db, kind, fields=("asset_id", "move_date"))
    await _template(db, kind, label_type="front", fields=("asset_id", "asset_name"))
    await _template(db, kind, label_type="container", fields=("container_name", "move_date"))
    await _generate(db, move, seeded_user, "top", "front", "container")

    await _patch(client, hdrs, f"/initiatives/{move.id}",
                 scheduled_start="2026-09-22T18:00:00Z")

    assert await _stale(client, hdrs, move) == {row.asset_id for row in rows}
    assert await _stale(client, hdrs, move, "container") == {crate.id}
    assert await _stale(client, hdrs, move, "front") == set()


@both_kinds
async def test_crate_rename_marks_the_crate_label(client, db, seeded_user, hdrs, kind):
    move, _, (first, _second) = await _move(db, servers=0, crates=2)
    await _template(db, kind, label_type="container", fields=("container_name",))
    await _generate(db, move, seeded_user, "container")

    await _patch(client, hdrs, f"/containers/{first.id}", name="crate-1B")

    assert await _stale(client, hdrs, move, "container") == {first.id}
    assert (await _generate(db, move, seeded_user, "container")).generated == 1
    after = await _bundle(client, hdrs, move, "container")
    assert "crate-1B" in after[first.id]["code"] and not after[first.id]["stale"]


# ── where it shows ───────────────────────────────────────────────────


@both_kinds
async def test_preview_counts_out_of_date_labels(client, db, seeded_user, hdrs, kind):
    move, (first, _, _), _ = await _move(db, servers=3)
    template = await _template(db, kind)
    await _generate(db, move, seeded_user)
    assert await _preview(client, hdrs, move) == (3, 0)

    await _patch(client, hdrs, f"/initiatives/assets/{first.id}", destination_rack="C9")
    assert await _preview(client, hdrs, move) == (2, 1)

    # a newer template version makes every label stale; none counts twice
    template.version += 1
    await db.commit()
    assert await _preview(client, hdrs, move) == (0, 3)


@both_kinds
async def test_kiosk_bundle_says_stale(client, db, seeded_user, hdrs, kind):
    move, (first, second), _ = await _move(db)
    await _template(db, kind)
    await _generate(db, move, seeded_user)
    await _patch(client, hdrs, f"/initiatives/assets/{first.id}", destination_rack="C9")

    labels = await _bundle(client, hdrs, move, url="/kiosk/labels/bundle")

    assert {entity_id: item["stale"] for entity_id, item in labels.items()} == {
        first.asset_id: True, second.asset_id: False}


async def test_the_stored_flag_still_counts(client, db, seeded_user, hdrs):
    move, (first, _), _ = await _move(db)
    await _template(db, "builder")
    await _generate(db, move, seeded_user)
    label = await db.scalar(select(GeneratedLabel).where(
        GeneratedLabel.entity_id == first.asset_id))
    label.stale = True
    await db.commit()

    assert await _stale(client, hdrs, move) == {first.asset_id}
    assert await _preview(client, hdrs, move) == (1, 1)
    assert (await _generate(db, move, seeded_user)).generated == 1


# ── what is left out ─────────────────────────────────────────────────


async def test_a_label_with_no_move_or_no_longer_on_it_is_left_out(
        client, db, seeded_user, hdrs):
    move, (first, second), (crate,) = await _move(db, crates=1)
    await _template(db, "builder")
    await _template(db, "builder", label_type="container", fields=("container_name",))
    await _generate(db, move, seeded_user, "top", "container")
    # every label is wrong now, and nothing on the move says so
    for asset_id in (first.asset_id, second.asset_id):
        (await db.get(Asset, asset_id)).name = "renamed"
    crate.name = "crate-1B"
    crate.archived_at = datetime.now(UTC)
    await db.delete(first)
    label = await db.scalar(select(GeneratedLabel).where(
        GeneratedLabel.entity_id == second.asset_id))
    label.initiative_id = None
    await db.commit()

    labels = (await db.scalars(select(GeneratedLabel))).all()
    assert len(labels) == 3
    assert await out_of_date_ids(db, labels) == set()
    assert await out_of_date_ids(db, []) == set()


# ── queries ──────────────────────────────────────────────────────────


async def test_the_roster_is_read_once_per_move_and_kind(db, seeded_user):
    """However many labels are asked about, and only their own servers."""
    await _template(db, "builder")
    await _template(db, "builder", label_type="front")
    await _template(db, "builder", label_type="container", fields=("container_name",))
    moves = []
    for _ in range(2):
        move, _rows, _crates = await _move(db, servers=0, crates=1)
        assets = [Asset(legacy_id=100 * len(moves) + n, name=f"s{n}") for n in range(1, 6)]
        db.add_all(assets)
        await db.flush()
        db.add_all([InitiativeAsset(initiative_id=move.id, asset_id=a.id) for a in assets])
        await db.commit()
        for dpi_key in ("203", "300"):
            await _generate(db, move, seeded_user, "top", "front", "container", dpi_key=dpi_key)
        moves.append(move)

    seen: list[tuple[str, object]] = []

    def note(_conn, _cursor, statement, parameters, *_):
        seen.append((statement, parameters))

    async with get_sessionmaker()() as session:
        labels = (await session.scalars(select(GeneratedLabel))).all()
        assert len(labels) == 2 * 2 * (5 + 5 + 1)
        event.listen(get_engine().sync_engine, "before_cursor_execute", note)
        try:
            assert await out_of_date_ids(session, labels) == set()
            rosters = [s for s, _ in seen if "FROM assets JOIN initiative_assets" in s]
            crates = [s for s, _ in seen if "FROM containers" in s]
            assert (len(rosters), len(crates)) == (2, 2)
            everything = len(seen)
            seen.clear()
            one_each = {(label.initiative_id, label.entity_type): label for label in labels}
            assert await out_of_date_ids(session, list(one_each.values())) == set()
            assert len(seen) == everything
            [(_, asked), _other] = [(s, p) for s, p in seen
                                    if "FROM assets JOIN initiative_assets" in s]
            assert len(asked) == 2              # the move and its one server
        finally:
            event.remove(get_engine().sync_engine, "before_cursor_execute", note)
