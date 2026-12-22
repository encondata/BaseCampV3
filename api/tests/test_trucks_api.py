"""Trucks API — CRUD, location updates, and the map query."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select

from serversherpa.db.models import (
    AuditLog, Client, Container, PermissionOverride, Person, PersonRole, Site,
    Truck, TruckContainer,
)

from tests.test_initiative_assets_api import _move
from tests.test_initiatives_client_scope import client_login
from tests.test_sites_api import login, make_login

LONG_AGO = datetime(2026, 1, 1, tzinfo=UTC)


async def test_crud_roundtrip_with_labels_and_audit(client, db, seeded_user):
    hdrs = await login(client)

    resp = await client.post("/trucks", headers=hdrs, json={"name": "Truck 1"})
    assert resp.status_code == 201, resp.text
    truck = resp.json()
    assert truck["status"] == "created"
    assert truck["status_label"] == "Created"
    assert truck["status_color"] == "#51606f"
    assert truck["container_count"] == 0
    assert truck["last_update"] is None
    truck_id = truck["id"]

    start = Site(name="Start Site")
    end = Site(name="End Site")
    db.add_all([start, end])
    container = Container(name="Crate A")
    db.add(container)
    await db.commit()
    initiative_id = await _move(client, hdrs)

    resp = await client.patch(f"/trucks/{truck_id}", headers=hdrs, json={
        "status": "in_transit",
        "start_site_id": str(start.id), "end_site_id": str(end.id),
        "initiative_id": initiative_id,
        "container_ids": [str(container.id)],
    })
    assert resp.status_code == 200, resp.text
    updated = resp.json()
    assert updated["status"] == "in_transit"
    assert updated["status_label"] == "In Transit"
    assert updated["start_site_name"] == "Start Site"
    assert updated["end_site_name"] == "End Site"
    assert updated["initiative_name"] == "Move A"
    assert updated["container_count"] == 1

    resp = await client.get("/trucks", headers=hdrs)
    assert resp.status_code == 200
    assert any(t["id"] == truck_id for t in resp.json())

    resp = await client.post(f"/trucks/{truck_id}/archive", headers=hdrs)
    assert resp.status_code == 204

    resp = await client.get("/trucks", headers=hdrs)
    assert all(t["id"] != truck_id for t in resp.json())        # excluded by default
    resp = await client.get("/trucks?include_archived=true", headers=hdrs)
    assert any(t["id"] == truck_id for t in resp.json())        # visible with flag

    resp = await client.post(f"/trucks/{truck_id}/unarchive", headers=hdrs)
    assert resp.status_code == 204

    rows = (await db.scalars(select(AuditLog).where(
        AuditLog.entity_type == "truck",
        AuditLog.entity_id == truck_id))).all()
    actions = {r.action for r in rows}
    assert {"create", "update", "archive", "restore"} <= actions


async def test_validation_codes(client, db, seeded_user):
    hdrs = await login(client)

    resp = await client.post("/trucks", headers=hdrs, json={"name": ""})
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "name_required"

    resp = await client.post("/trucks", headers=hdrs, json={
        "name": "T", "status": "teleporting"})
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "unknown_status"

    resp = await client.post("/trucks", headers=hdrs, json={
        "name": "T", "start_site_id": str(uuid.uuid4())})
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "site_not_found"

    resp = await client.post("/trucks", headers=hdrs, json={
        "name": "T", "initiative_id": str(uuid.uuid4())})
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "initiative_not_found"

    resp = await client.post("/trucks", headers=hdrs, json={
        "name": "T", "container_ids": [str(uuid.uuid4())]})
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "container_not_found"

    resp = await client.post("/trucks", headers=hdrs, json={"name": "T2"})
    assert resp.status_code == 201
    truck_id = resp.json()["id"]
    resp = await client.patch(f"/trucks/{truck_id}", headers=hdrs,
                              json={"bogus_field": 1})
    assert resp.status_code == 422


async def test_updates_post_list_clear_and_last_update(client, db, seeded_user):
    hdrs = await login(client)
    resp = await client.post("/trucks", headers=hdrs, json={"name": "Truck U"})
    assert resp.status_code == 201
    truck_id = resp.json()["id"]

    resp = await client.post(f"/trucks/{truck_id}/updates", headers=hdrs, json={
        "location": "39.0, -77.4",
        "recorded_at": "2026-01-01T00:00:00Z"})
    assert resp.status_code == 201, resp.text
    first = resp.json()
    assert first["lat"] == 39.0 and first["lng"] == -77.4
    assert first["source"] == "manual"
    assert first["recorded_at"] is not None

    resp = await client.post(f"/trucks/{truck_id}/updates", headers=hdrs, json={
        "location": {"lat": 40.0, "lng": -78.0},
        "recorded_at": "2026-01-01T01:00:00Z"})
    assert resp.status_code == 201, resp.text
    second = resp.json()
    assert second["lat"] == 40.0 and second["lng"] == -78.0

    resp = await client.post(f"/trucks/{truck_id}/updates", headers=hdrs, json={
        "location": "abc"})
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "invalid_location"

    resp = await client.get(f"/trucks/{truck_id}/updates", headers=hdrs)
    assert resp.status_code == 200
    listing = resp.json()
    assert len(listing) == 2
    assert listing[0]["id"] == second["id"]      # newest-first
    assert listing[1]["id"] == first["id"]

    resp = await client.get(f"/trucks/{truck_id}", headers=hdrs)
    assert resp.status_code == 200
    assert resp.json()["last_update"]["lat"] == 40.0

    resp = await client.delete(f"/trucks/{truck_id}/updates", headers=hdrs)
    assert resp.status_code == 204

    resp = await client.get(f"/trucks/{truck_id}/updates", headers=hdrs)
    assert resp.json() == []

    resp = await client.get(f"/trucks/{truck_id}", headers=hdrs)
    assert resp.json()["last_update"] is None


async def test_map_excludes_historical_archived_and_unlocated(client, db, seeded_user):
    hdrs = await login(client)

    async def _make_truck(name, status):
        resp = await client.post("/trucks", headers=hdrs,
                                 json={"name": name, "status": status})
        assert resp.status_code == 201, resp.text
        return resp.json()["id"]

    mapped_id = await _make_truck("Mapped", "in_transit")
    historical_id = await _make_truck("Historical", "historical")
    archived_id = await _make_truck("Archived", "active")
    unlocated_id = await _make_truck("Unlocated", "active")

    for tid in (mapped_id, historical_id, archived_id):
        resp = await client.post(f"/trucks/{tid}/updates", headers=hdrs, json={
            "location": {"lat": 39.0, "lng": -77.0},
            "recorded_at": "2026-01-01T00:00:00Z"})
        assert resp.status_code == 201
        resp = await client.post(f"/trucks/{tid}/updates", headers=hdrs, json={
            "location": {"lat": 39.1, "lng": -77.1},
            "recorded_at": "2026-01-01T01:00:00Z"})
        assert resp.status_code == 201

    resp = await client.post(f"/trucks/{archived_id}/archive", headers=hdrs)
    assert resp.status_code == 204

    resp = await client.get("/trucks/map", headers=hdrs)
    assert resp.status_code == 200
    ids = {t["id"] for t in resp.json()}
    assert ids == {mapped_id}                    # historical/archived/unlocated excluded
    assert unlocated_id not in ids

    resp = await client.get("/trucks/map?trails=true", headers=hdrs)
    assert resp.status_code == 200
    point = next(t for t in resp.json() if t["id"] == mapped_id)
    assert [p["lat"] for p in point["trail"]] == [39.0, 39.1]  # oldest-first


async def test_gates(client, db, seeded_user):
    org = Client(name="Gate Org")
    db.add(org)
    await db.commit()
    hdrs = await client_login(db, client, org.id)

    resp = await client.get("/trucks", headers=hdrs)
    assert resp.status_code == 403


async def test_patch_rejects_null_for_required_fields(client, db, seeded_user):
    hdrs = await login(client)
    resp = await client.post("/trucks", headers=hdrs, json={"name": "Req"})
    assert resp.status_code == 201, resp.text
    truck_id = resp.json()["id"]

    for field in ("status", "contact_info", "team_drive", "tracking_type"):
        resp = await client.patch(f"/trucks/{truck_id}", headers=hdrs,
                                  json={field: None})
        assert resp.status_code == 422, (field, resp.text)
        assert resp.json()["detail"]["code"] == f"{field}_required"

    resp = await client.patch(f"/trucks/{truck_id}", headers=hdrs,
                              json={"driver_name": None})
    assert resp.status_code == 200, resp.text
    assert resp.json()["driver_name"] is None


async def _staff_without(db, client, resource, action, email):
    """A global staff persona with every permission the seeded `staff` role
    holds, except `resource`/`action`, revoked via a PermissionOverride."""
    person = Person(first_name="Ch", last_name="Anger")
    db.add(person)
    await db.flush()
    db.add(PersonRole(person_id=person.id, role="staff"))
    db.add(PermissionOverride(person_id=person.id, resource=resource,
                              action=action, allow=False))
    await db.commit()
    return await make_login(db, client, person, email)


async def test_create_requires_add_not_just_change(client, db, seeded_user):
    admin = await login(client)
    changer = await _staff_without(db, client, "trucks", "add",
                                   "changer@test.example.com")

    resp = await client.post("/trucks", headers=changer, json={"name": "Sneaky"})
    assert resp.status_code == 403

    resp = await client.post("/trucks", headers=admin, json={"name": "Legit"})
    assert resp.status_code == 201, resp.text


async def test_archive_and_clear_updates_require_delete_not_just_change(
        client, db, seeded_user):
    admin = await login(client)
    truck_id = (await client.post("/trucks", headers=admin,
                                  json={"name": "Gated"})).json()["id"]
    await client.post(f"/trucks/{truck_id}/updates", headers=admin,
                      json={"location": "39.0, -77.4"})

    changer = await _staff_without(db, client, "trucks", "delete",
                                   "changer2@test.example.com")

    assert (await client.post(f"/trucks/{truck_id}/archive",
                              headers=changer)).status_code == 403
    assert (await client.post(f"/trucks/{truck_id}/unarchive",
                              headers=changer)).status_code == 403
    assert (await client.delete(f"/trucks/{truck_id}/updates",
                                headers=changer)).status_code == 403

    assert (await client.post(f"/trucks/{truck_id}/archive",
                              headers=admin)).status_code == 204
    assert (await client.post(f"/trucks/{truck_id}/unarchive",
                              headers=admin)).status_code == 204
    assert (await client.delete(f"/trucks/{truck_id}/updates",
                                headers=admin)).status_code == 204


# ── a crate rides on one truck ────────────────────────────────────

async def _loaded(db, name, *crates, **fields):
    """A truck with these crates on it."""
    truck = Truck(name=name, updated_at=LONG_AGO, **fields)
    db.add(truck)
    await db.flush()
    db.add_all([TruckContainer(truck_id=truck.id, container_id=c.id) for c in crates])
    await db.commit()
    return truck


async def _crates(db, *names):
    crates = [Container(name=n) for n in names]
    db.add_all(crates)
    await db.commit()
    return crates


async def _links(db):
    """crate id -> the trucks it is on"""
    out = {}
    for truck_id, crate_id in (await db.execute(
            select(TruckContainer.truck_id, TruckContainer.container_id))).all():
        out.setdefault(crate_id, set()).add(truck_id)
    return out


async def _audits(db, truck_id, action="update"):
    return list(await db.scalars(select(AuditLog).where(
        AuditLog.entity_type == "truck", AuditLog.entity_id == str(truck_id),
        AuditLog.action == action)))


async def test_adding_a_crate_in_the_portal_moves_it(client, db, seeded_user):
    hdrs = await login(client)
    actor_id = seeded_user.id
    moving, stays = await _crates(db, "Crate 7", "Crate 8")
    a = await _loaded(db, "Truck A", moving, stays)
    b = await _loaded(db, "Truck B")
    a_id, b_id, moving_id, stays_id = a.id, b.id, moving.id, stays.id

    resp = await client.patch(f"/trucks/{b_id}", headers=hdrs,
                              json={"container_ids": [str(moving_id)]})
    assert resp.status_code == 200, resp.text
    assert [c["name"] for c in resp.json()["containers"]] == ["Crate 7"]

    db.expire_all()
    assert await _links(db) == {moving_id: {b_id}, stays_id: {a_id}}
    # the truck it came off says so in its own history, by whom, and is touched
    [row] = await _audits(db, a_id)
    assert row.changes["containers"] == {"from": ["Crate 7", "Crate 8"], "to": ["Crate 8"]}
    assert row.actor_person_id == actor_id
    assert (await db.get(Truck, a_id)).updated_at > LONG_AGO
    [row] = await _audits(db, b_id)
    assert row.changes == {"container_ids": {"from": [], "to": [str(moving_id)]}}


async def test_two_crates_off_one_truck_make_one_audit_row(client, db, seeded_user):
    hdrs = await login(client)
    one, two, three = await _crates(db, "Crate 1", "Crate 2", "Crate 3")
    a = await _loaded(db, "Truck A", one, two)
    # an archived truck gives up its crate like any other
    old = await _loaded(db, "Old Truck", three, archived_at=LONG_AGO, status="historical")
    b = await _loaded(db, "Truck B")
    a_id, old_id, b_id, ids = a.id, old.id, b.id, [one.id, two.id, three.id]

    resp = await client.patch(f"/trucks/{b_id}", headers=hdrs,
                              json={"container_ids": [str(i) for i in ids]})
    assert resp.status_code == 200, resp.text

    db.expire_all()
    assert await _links(db) == {i: {b_id} for i in ids}
    [row] = await _audits(db, a_id)
    assert row.changes["containers"] == {"from": ["Crate 1", "Crate 2"], "to": []}
    [row] = await _audits(db, old_id)
    assert row.changes["containers"] == {"from": ["Crate 3"], "to": []}


async def test_saving_a_trucks_own_crates_again_changes_nothing(client, db, seeded_user):
    hdrs = await login(client)
    [crate] = await _crates(db, "Crate 7")
    a = await _loaded(db, "Truck A", crate)
    a_id, crate_id = a.id, crate.id

    resp = await client.patch(f"/trucks/{a_id}", headers=hdrs,
                              json={"container_ids": [str(crate_id)]})
    assert resp.status_code == 200, resp.text

    db.expire_all()
    assert await _links(db) == {crate_id: {a_id}}
    assert await _audits(db, a_id) == []
    assert (await db.get(Truck, a_id)).updated_at == LONG_AGO


async def test_a_save_that_names_no_crates_leaves_a_moved_one_where_it_is(
        client, db, seeded_user):
    """Truck A's form was opened with crate 7 on it, then the crate went to Truck B. Saving A
    without `container_ids` (the form's list was not changed) must not bring it back."""
    hdrs = await login(client)
    [crate, stays] = await _crates(db, "Crate 7", "Crate 8")
    a = await _loaded(db, "Truck A", crate, stays)
    b = await _loaded(db, "Truck B")
    a_id, b_id, crate_id, stays_id = a.id, b.id, crate.id, stays.id
    resp = await client.patch(f"/trucks/{b_id}", headers=hdrs,
                              json={"container_ids": [str(crate_id)]})
    assert resp.status_code == 200, resp.text

    resp = await client.patch(f"/trucks/{a_id}", headers=hdrs, json={"driver_name": "Grace"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["driver_name"] == "Grace"

    db.expire_all()
    assert await _links(db) == {crate_id: {b_id}, stays_id: {a_id}}


async def test_creating_a_truck_with_a_crate_from_another_moves_it(
        client, db, seeded_user):
    hdrs = await login(client)
    [crate] = await _crates(db, "Crate 7")
    a = await _loaded(db, "Truck A", crate)
    a_id, crate_id = a.id, crate.id

    resp = await client.post("/trucks", headers=hdrs, json={
        "name": "Truck B", "container_ids": [str(crate_id), str(crate_id)]})
    assert resp.status_code == 201, resp.text
    b_id = uuid.UUID(resp.json()["id"])
    assert resp.json()["container_count"] == 1

    db.expire_all()
    assert await _links(db) == {crate_id: {b_id}}
    [row] = await _audits(db, a_id)
    assert row.changes["containers"] == {"from": ["Crate 7"], "to": []}
    assert (await db.get(Truck, a_id)).updated_at > LONG_AGO


async def test_creating_a_truck_with_a_crate_from_another_also_needs_change(
        client, db, seeded_user):
    """It takes the crate off the other truck, which is a change to that truck."""
    adder = await _staff_without(db, client, "trucks", "change", "adder@test.example.com")
    taken, free = await _crates(db, "Crate 7", "Crate 8")
    a = await _loaded(db, "Truck A", taken)
    a_id, taken_id = a.id, taken.id

    resp = await client.post("/trucks", headers=adder, json={
        "name": "Truck B", "container_ids": [str(free.id), str(taken_id)]})
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"] == {"code": "crate_move_forbidden"}

    db.expire_all()
    assert list(await db.scalars(select(Truck.name))) == ["Truck A"]
    assert await _links(db) == {taken_id: {a_id}}
    assert (await db.get(Truck, a_id)).updated_at == LONG_AGO
    assert await db.scalar(select(AuditLog).where(AuditLog.entity_type == "truck")) is None


async def test_creating_a_truck_with_a_free_crate_needs_only_add(client, db, seeded_user):
    adder = await _staff_without(db, client, "trucks", "change", "adder@test.example.com")
    [free] = await _crates(db, "Crate 8")
    resp = await client.post("/trucks", headers=adder, json={
        "name": "Truck B", "container_ids": [str(free.id)]})
    assert resp.status_code == 201, resp.text
    assert [c["name"] for c in resp.json()["containers"]] == ["Crate 8"]
