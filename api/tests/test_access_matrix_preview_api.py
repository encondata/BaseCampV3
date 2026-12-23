"""POST /access/roles/{name}/matrix/preview — who a matrix change affects."""
import pytest
from sqlalchemy import select, text

from serversherpa.api.routes import access as access_routes
from serversherpa.db.models import (
    AccessGroup, AccessGroupMember, Client, Partner, PermissionOverride, Person,
    PersonRole, ResourceGroupGate, RolePermission,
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


# ── a change at one organization only (SS-675) ──────────────────────


async def _orgs(db, model, *names):
    orgs = [model(name=n) for n in names]
    db.add_all(orgs)
    await db.commit()
    return [o.id for o in orgs]


async def _member(db, *grants, override=None):
    """A person with `grants` [(role, {"client_id": ...})]; `override` is one
    (resource, action, allow)."""
    p = Person(first_name="Two", last_name="Roles")
    db.add(p)
    await db.flush()
    for role, anchor in grants:
        db.add(PersonRole(person_id=p.id, role=role, **anchor))
    if override:
        resource, action, allow = override
        db.add(PermissionOverride(person_id=p.id, resource=resource, action=action,
                                  allow=allow))
    await db.commit()
    return p


async def _preview_cell(client, db, hdrs, role, cell, on):
    """Preview `role` with one cell turned on or off and nothing else changed.
    Returns (affected_count, that cell's flips, that cell's masks) of the
    role's only member."""
    matrix = {}
    for rp in await db.scalars(select(RolePermission).where(RolePermission.role == role)):
        matrix.setdefault(rp.resource, {})[rp.action] = True
    matrix.setdefault("access", {})["view"] = True      # the editor always sends it
    resource, action = cell
    matrix.setdefault(resource, {})[action] = on
    resp = await client.post(f"/access/roles/{role}/matrix/preview", headers=hdrs,
                             json={"matrix": matrix})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert f"{resource}:{action}" in body["granted" if on else "revoked"]
    [member] = body["members"]
    # nothing but the cell asked about ever flips
    assert all((f["resource"], f["action"]) == cell for f in member["flips"])
    return (body["affected_count"], member["flips"],
            [m for m in member["masked"] if (m["resource"], m["action"]) == cell])


def _flip(cell, on):
    return {"resource": cell[0], "action": cell[1], "from": not on, "to": on}


TWO_WAYS = pytest.mark.parametrize("cell,on", [(("assets", "view"), False),
                                               (("clients", "change"), True)])


@TWO_WAYS
async def test_a_change_at_one_client_is_a_flip(client, db, seeded_user, cell, on):
    """An owner at A who is a viewer at B and C: the owner role still allows
    the cell somewhere, but at B and C it changes. One flip, one person."""
    hdrs = await login_admin(client, db, seeded_user)
    a, b, c = await _orgs(db, Client, "Acme", "Bravo", "Cargo")
    await _member(db, ("client_owner", {"client_id": a}),
                  ("client_viewer", {"client_id": b}), ("client_viewer", {"client_id": c}))
    assert await _preview_cell(client, db, hdrs, "client_viewer", cell, on) == (
        1, [_flip(cell, on)], [])


async def test_a_change_at_one_partner_is_a_flip(client, db, seeded_user):
    hdrs = await login_admin(client, db, seeded_user)
    p, q = await _orgs(db, Partner, "Pack", "Quick")
    await _member(db, ("vendor_owner", {"partner_id": p}), ("vendor_viewer", {"partner_id": q}))
    cell = ("workers", "view")
    assert await _preview_cell(client, db, hdrs, "vendor_viewer", cell, True) == (
        1, [_flip(cell, True)], [])


@pytest.mark.parametrize("vendor_role", ["vendor_viewer", "vendor_admin"])
async def test_a_change_on_ones_own_row_is_a_flip(client, db, seeded_user, vendor_role):
    """The worker role is what shows a worker their own row, whether or not
    their vendor role shows them the partner's workers."""
    hdrs = await login_admin(client, db, seeded_user)
    [p] = await _orgs(db, Partner, "Pack")
    await _member(db, (vendor_role, {"partner_id": p}), ("worker", {}))
    cell = ("workers", "view")
    assert await _preview_cell(client, db, hdrs, "worker", cell, False) == (
        1, [_flip(cell, False)], [])


@TWO_WAYS
async def test_a_staff_member_who_is_a_contact_stays_masked(client, db, seeded_user, cell, on):
    """Staff access covers every client, so the contact role changes nothing."""
    hdrs = await login_admin(client, db, seeded_user)
    [b] = await _orgs(db, Client, "Bravo")
    await _member(db, ("staff", {}), ("client_viewer", {"client_id": b}))
    assert await _preview_cell(client, db, hdrs, "client_viewer", cell, on) == (
        0, [], [{"resource": cell[0], "action": cell[1], "by": "role"}])


@TWO_WAYS
async def test_an_override_masks_the_cell_at_every_client(client, db, seeded_user, cell, on):
    hdrs = await login_admin(client, db, seeded_user)
    a, b = await _orgs(db, Client, "Acme", "Bravo")
    await _member(db, ("client_owner", {"client_id": a}), ("client_viewer", {"client_id": b}),
                  override=(*cell, True))
    assert await _preview_cell(client, db, hdrs, "client_viewer", cell, on) == (
        0, [], [{"resource": cell[0], "action": cell[1], "by": "override"}])


@TWO_WAYS
async def test_one_client_previews_as_before(client, db, seeded_user, cell, on):
    """At a single client the roles add up: a lone viewer flips, and one who
    is an admin there too is masked by that role."""
    hdrs = await login_admin(client, db, seeded_user)
    [a] = await _orgs(db, Client, "Acme")
    viewer = await _member(db, ("client_viewer", {"client_id": a}))
    assert await _preview_cell(client, db, hdrs, "client_viewer", cell, on) == (
        1, [_flip(cell, on)], [])
    db.add(PersonRole(person_id=viewer.id, role="client_admin", client_id=a))
    await db.commit()
    assert await _preview_cell(client, db, hdrs, "client_viewer", cell, on) == (
        0, [], [{"resource": cell[0], "action": cell[1], "by": "role"}])
