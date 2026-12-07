"""POST /access/roles/{name}/matrix/preview — who a matrix change affects."""
from sqlalchemy import select, text

from serversherpa.api.routes import access as access_routes
from serversherpa.db.models import (
    AccessGroup, AccessGroupMember, PermissionOverride, Person, PersonRole,
    ResourceGroupGate, RolePermission,
)
from tests.test_access_roles_api import full_matrix, login_admin, shown_matrix


async def _staffer(db, first):
    p = Person(first_name=first, last_name="Staff")
    db.add(p)
    await db.flush()
    db.add(PersonRole(person_id=p.id, role="staff"))
    await db.commit()
    return p


async def test_preview_lists_flips_and_masks(client, db, seeded_user):
    hdrs = await login_admin(client, db, seeded_user)
    plain = await _staffer(db, "Plain")
    overridden = await _staffer(db, "Over")
    db.add(PermissionOverride(person_id=overridden.id, resource="workers",
                              action="delete", allow=True))
    await db.commit()

    matrix = full_matrix(workers_delete=False)
    matrix["settings"]["change"] = True
    resp = await client.post("/access/roles/staff/matrix/preview", headers=hdrs,
                             json={"matrix": matrix})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["role"] == "staff"
    assert body["granted"] == ["settings:change"]
    assert body["revoked"] == ["workers:delete"]
    assert body["member_count"] == 2
    assert body["affected_count"] == 2
    by_name = {m["display_name"]: m for m in body["members"]}
    p = by_name["Plain Staff"]
    assert {(f["resource"], f["action"], f["to"]) for f in p["flips"]} == {
        ("workers", "delete", False), ("settings", "change", True)}
    assert p["masked"] == []
    o = by_name["Over Staff"]
    assert [(f["resource"], f["action"]) for f in o["flips"]] == [("settings", "change")]
    assert o["masked"] == [{"resource": "workers", "action": "delete", "by": "override"}]
    # nothing was written
    n = (await db.execute(text(
        "SELECT count(*) FROM role_permissions WHERE role='staff' "
        "AND resource='workers' AND action='delete'"))).scalar_one()
    assert n == 1


async def test_preview_masks_gate_and_other_role(client, db, seeded_user):
    hdrs = await login_admin(client, db, seeded_user)
    gated = await _staffer(db, "Gated")
    g = AccessGroup(name="Finance")
    db.add(g)
    await db.flush()
    db.add(ResourceGroupGate(resource="settings", group_id=g.id))
    two = await _staffer(db, "Two")
    db.add(PersonRole(person_id=two.id, role="worker"))
    await db.commit()

    matrix = full_matrix()
    matrix["settings"]["change"] = True          # gated for Gated (not a member)
    matrix["workers"]["view"] = False            # worker still grants workers:view for Two
    resp = await client.post("/access/roles/staff/matrix/preview", headers=hdrs,
                             json={"matrix": matrix})
    assert resp.status_code == 200, resp.text
    by_name = {m["display_name"]: m for m in resp.json()["members"]}
    assert {"resource": "settings", "action": "change", "by": "gate"} in by_name["Gated Staff"]["masked"]
    assert {"resource": "workers", "action": "view", "by": "role"} in by_name["Two Staff"]["masked"]


async def test_preview_empty_role_and_guards(client, db, seeded_user):
    hdrs = await login_admin(client, db, seeded_user)
    resp = await client.post("/access/roles/staff/matrix/preview", headers=hdrs,
                             json={"matrix": full_matrix()})
    assert resp.status_code == 200, resp.text
    assert resp.json()["member_count"] == 0 and resp.json()["members"] == []
    assert resp.json()["granted"] == [] and resp.json()["revoked"] == []
    # same guards as the PUT
    resp = await client.post("/access/roles/admin/matrix/preview", headers=hdrs,
                             json={"matrix": full_matrix()})
    assert resp.status_code == 403
    m = full_matrix()
    m["access"]["view"] = False
    resp = await client.post("/access/roles/staff/matrix/preview", headers=hdrs,
                             json={"matrix": m})
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "access_view_locked"


async def test_resolves_once_per_access_signature(client, db, seeded_user, monkeypatch):
    hdrs = await login_admin(client, db, seeded_user)
    for i in range(4):
        await _staffer(db, f"Same{i}")
    odd = await _staffer(db, "Odd")
    db.add(PermissionOverride(person_id=odd.id, resource="workers",
                              action="delete", allow=True))
    await db.commit()

    real = access_routes.effective_cells
    calls = []

    async def counting(*args, **kwargs):
        calls.append((args[1], kwargs.get("role_grants_override") is not None))
        return await real(*args, **kwargs)

    monkeypatch.setattr(access_routes, "effective_cells", counting)

    matrix = full_matrix(workers_delete=False)
    resp = await client.post("/access/roles/staff/matrix/preview", headers=hdrs,
                             json={"matrix": matrix})
    assert resp.status_code == 200, resp.text
    # two signatures (the four identical staffers, and the overridden one)
    # x current + draft
    assert len(calls) == 4, calls
    body = resp.json()
    assert body["member_count"] == 5 and len(body["members"]) == 5
    by_name = {m["display_name"]: m for m in body["members"]}
    for i in range(4):
        row = by_name[f"Same{i} Staff"]
        assert [(f["resource"], f["action"], f["to"]) for f in row["flips"]] == [
            ("workers", "delete", False)]
        assert row["masked"] == []
    assert by_name["Odd Staff"]["flips"] == []
    assert by_name["Odd Staff"]["masked"] == [
        {"resource": "workers", "action": "delete", "by": "override"}]
    assert body["affected_count"] == 4


async def test_stale_role_permission_row_does_not_500(client, db, seeded_user):
    hdrs = await login_admin(client, db, seeded_user)
    await _staffer(db, "Plain")
    db.add(RolePermission(role="staff", resource="retired_thing", action="view"))
    await db.commit()

    resp = await client.post("/access/roles/staff/matrix/preview", headers=hdrs,
                             json={"matrix": full_matrix()})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["granted"] == [] and body["revoked"] == []
    assert all("retired_thing" not in (f["resource"] for f in m["flips"])
               and "retired_thing" not in (k["resource"] for k in m["masked"])
               for m in body["members"])


async def test_preview_with_learning_off_leaves_learning_out(
        learning_off, client, db, seeded_user):
    """Staff's stored learning:view grant is hidden, not revoked: a draft
    without it previews no Learning change, and a draft naming it is refused."""
    hdrs = await login_admin(client, db, seeded_user)
    await _staffer(db, "Plain")
    resp = await client.post("/access/roles/staff/matrix/preview", headers=hdrs,
                             json={"matrix": shown_matrix(workers_delete=False)})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["granted"] == [] and body["revoked"] == ["workers:delete"]
    assert all(f["resource"] != "learning" for m in body["members"] for f in m["flips"])
    assert all(k["resource"] != "learning" for m in body["members"] for k in m["masked"])

    resp = await client.post("/access/roles/staff/matrix/preview", headers=hdrs,
                             json={"matrix": {**shown_matrix(), "learning": {"view": True}}})
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "unknown_resource"
