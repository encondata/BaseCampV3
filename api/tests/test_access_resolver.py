"""Unit tests for effective-permission resolution — precedence, hard gates,
group gating, floor, multi-role union, scope sets, rank rules, and what a
person may do at each organization (SS-675)."""
import pytest
from sqlalchemy import text

from serversherpa.access.resolver import (
    can_touch_rank, resolve_access, resolve_access_many,
)
from serversherpa.db.models import (
    AccessGroup, AccessGroupMember, Client, Partner, PermissionOverride,
    Person, PersonRole, ResourceGroupGate,
)
from tests.conftest import LEARNING_OFF_APPS


async def make_person(db, role, *, client_id=None, partner_id=None):
    p = Person(first_name="T", last_name=role)
    db.add(p)
    await db.flush()
    db.add(PersonRole(person_id=p.id, role=role,
                      client_id=client_id, partner_id=partner_id))
    await db.commit()
    return p


async def test_role_grants_flow_through(db):
    p = await make_person(db, "staff")
    a = await resolve_access(db, p.id)
    assert a.perms["workers"] == {"view": True, "add": True,
                                  "change": True, "delete": True}
    assert a.perms["settings"]["change"] is False
    assert a.max_rank == 40 and a.is_global


async def test_override_beats_role(db):
    p = await make_person(db, "staff")
    db.add(PermissionOverride(person_id=p.id, resource="workers",
                              action="delete", allow=False))
    db.add(PermissionOverride(person_id=p.id, resource="settings",
                              action="change", allow=True))
    await db.commit()
    a = await resolve_access(db, p.id)
    assert a.perms["workers"]["delete"] is False   # deny beats role grant
    assert a.perms["settings"]["change"] is True   # allow beats role absence


async def test_group_gate_blocks_nonmembers_below_rank_60(db):
    p = await make_person(db, "staff")
    g = AccessGroup(name="Finance")
    db.add(g)
    await db.flush()
    db.add(ResourceGroupGate(resource="clients", group_id=g.id))
    await db.commit()
    a = await resolve_access(db, p.id)
    assert a.perms["clients"]["view"] is False     # staff (40) gated off
    db.add(AccessGroupMember(group_id=g.id, person_id=p.id))
    await db.commit()
    a = await resolve_access(db, p.id)
    assert a.perms["clients"]["view"] is True      # member again


async def test_rank_60_bypasses_gate(db):
    p = await make_person(db, "admin")
    g = AccessGroup(name="Finance")
    db.add(g)
    await db.flush()
    db.add(ResourceGroupGate(resource="clients", group_id=g.id))
    await db.commit()
    a = await resolve_access(db, p.id)
    assert a.perms["clients"]["view"] is True


async def test_override_beats_group_gate(db):
    p = await make_person(db, "staff")
    g = AccessGroup(name="Finance")
    db.add(g)
    await db.flush()
    db.add(ResourceGroupGate(resource="clients", group_id=g.id))
    db.add(PermissionOverride(person_id=p.id, resource="clients",
                              action="view", allow=True))
    await db.commit()
    a = await resolve_access(db, p.id)
    assert a.perms["clients"]["view"] is True


async def test_developer_only_immune_to_matrix_and_overrides(db):
    p = await make_person(db, "founder")
    db.add(PermissionOverride(person_id=p.id, resource="devtools",
                              action="view", allow=True))
    await db.execute(text(
        "INSERT INTO role_permissions (role, resource, action) "
        "VALUES ('founder','devtools','view') ON CONFLICT DO NOTHING"))
    await db.commit()
    a = await resolve_access(db, p.id)
    assert a.perms["devtools"]["view"] is False    # hard gate wins
    d = await make_person(db, "developer")
    ad = await resolve_access(db, d.id)
    assert ad.perms["devtools"]["view"] is True


async def test_always_viewable_floor_and_anchor_gate(db):
    staff = await make_person(db, "staff")
    a = await resolve_access(db, staff.id)
    assert a.perms["access"]["view"] is True       # floor for global anchor
    c = Client(name="Acme")
    db.add(c)
    await db.flush()
    ext = await make_person(db, "client_viewer", client_id=c.id)
    ae = await resolve_access(db, ext.id)
    assert ae.perms["access"]["view"] is False     # anchor gate beats floor
    assert ae.perms["users"]["view"] is False      # users invisible to client anchor
    assert ae.perms["clients"]["view"] is True
    assert ae.client_ids == {c.id} and not ae.is_global


async def test_multi_role_union(db):
    c = Client(name="Acme")
    db.add(c)
    await db.flush()
    p = await make_person(db, "worker")
    db.add(PersonRole(person_id=p.id, role="client_viewer", client_id=c.id))
    await db.commit()
    a = await resolve_access(db, p.id)
    assert a.perms["workers"]["view"] is True      # from worker
    assert a.perms["clients"]["view"] is True      # from client_viewer
    assert a.anchors == {"self", "client"}
    assert a.max_rank == 10


async def test_revoked_grants_ignored(db):
    from datetime import UTC, datetime
    p = await make_person(db, "admin")
    await db.execute(text(
        "UPDATE person_roles SET revoked_at = :now WHERE person_id = :pid"),
        {"now": datetime.now(UTC), "pid": p.id})
    await db.commit()
    a = await resolve_access(db, p.id)
    assert a.max_rank == 0
    assert a.perms["users"]["view"] is False


def test_can_touch_rank():
    assert can_touch_rank(100, 100) is True    # top rank manages peers
    assert can_touch_rank(100, 60) is True
    assert can_touch_rank(80, 60) is True
    assert can_touch_rank(60, 60) is False     # strictly below only
    assert can_touch_rank(40, 60) is False
    assert can_touch_rank(60, 100) is False


async def test_role_grants_override_replaces_one_role(db):
    p = await make_person(db, "staff")
    a = await resolve_access(db, p.id, role_grants_override={
        "staff": {("workers", "view"), ("access", "view")}})
    assert a.perms["workers"] == {"view": True, "add": False,
                                  "change": False, "delete": False}
    # a role the person does not hold is ignored
    b = await resolve_access(db, p.id, role_grants_override={
        "admin": {("settings", "change")}})
    assert b.perms["settings"]["change"] is False
    # no override -> unchanged behavior
    c = await resolve_access(db, p.id)
    assert c.perms["workers"]["delete"] is True


async def test_effective_cells_override_keeps_sourcing(db):
    from serversherpa.access.effective import effective_cells
    p = await make_person(db, "staff")
    db.add(PermissionOverride(person_id=p.id, resource="workers",
                              action="view", allow=True))
    await db.commit()
    eff = await effective_cells(db, p.id, role_grants_override={
        "staff": {("access", "view")}})
    assert eff.cells["workers"]["view"] == {"value": True, "source": "override"}
    assert eff.cells["workers"]["add"] == {"value": False, "source": "role"}


async def test_resolve_access_many_matches_resolve_access_per_person(db):
    """The batch resolver (notification fan-out, the @mention picker) must
    agree with `resolve_access` exactly: roles, anchors, scope sets,
    overrides, group gates and the rank-60 gate bypass."""
    acme = Client(name="Batch Acme")
    vendor = Partner(name="Batch Vendor")
    db.add_all([acme, vendor])
    await db.flush()
    staff = await make_person(db, "staff")
    admin = await make_person(db, "admin")
    client_user = await make_person(db, "client_viewer", client_id=acme.id)
    vendor_user = await make_person(db, "vendor_viewer", partner_id=vendor.id)
    two_roles = await make_person(db, "staff")
    db.add(PersonRole(person_id=two_roles.id, role="client_admin", client_id=acme.id))
    gated_member = await make_person(db, "staff")
    no_roles = Person(first_name="T", last_name="none")
    db.add(no_roles)
    group = AccessGroup(name="Batch gate")
    db.add(group)
    await db.flush()
    db.add(ResourceGroupGate(resource="clients", group_id=group.id))
    db.add(AccessGroupMember(group_id=group.id, person_id=gated_member.id))
    db.add(PermissionOverride(person_id=staff.id, resource="wiki", action="delete",
                              allow=True))
    db.add(PermissionOverride(person_id=client_user.id, resource="wiki", action="view",
                              allow=False))
    await db.commit()

    people = [staff, admin, client_user, vendor_user, two_roles, gated_member, no_roles]
    batch = await resolve_access_many(db, [p.id for p in people] + [staff.id])
    assert set(batch) == {p.id for p in people}
    for p in people:
        assert batch[p.id] == await resolve_access(db, p.id), p.last_name
    assert await resolve_access_many(db, []) == {}


async def test_a_held_learning_admin_grants_nothing_with_learning_off(apps_env, db):
    """A hidden role is inert: worker + learning_admin resolves exactly as a
    plain worker while Learning is off, and as both once it's back on."""
    apps_env(LEARNING_OFF_APPS)
    plain = await make_person(db, "worker")
    held = await make_person(db, "worker")
    db.add(PersonRole(person_id=held.id, role="learning_admin"))
    await db.commit()

    want = await resolve_access(db, plain.id)
    for got in (await resolve_access(db, held.id),
                (await resolve_access_many(db, [held.id]))[held.id]):
        assert got.role_names == ["worker"]
        assert got.max_rank == want.max_rank == 10
        assert got.is_global is False and got.anchors == want.anchors
        assert got.perms == want.perms
        assert not any(got.perms["learning"].values())

    apps_env("")
    on = await resolve_access(db, held.id)
    assert on.role_names == ["learning_admin", "worker"]
    assert on.max_rank == 40 and on.is_global
    assert on.perms["learning"]["add"] is True


# ── each role counts only at its own organization (SS-675) ──────────


async def make_contact(db, *grants, overrides=()):
    """A person with `grants` [(role, {"client_id": ...})] and permission
    `overrides` [(resource, action, allow)]."""
    p = Person(first_name="T", last_name="contact")
    db.add(p)
    await db.flush()
    for role, anchor in grants:
        db.add(PersonRole(person_id=p.id, role=role, **anchor))
    for resource, action, allow in overrides:
        db.add(PermissionOverride(person_id=p.id, resource=resource,
                                  action=action, allow=allow))
    await db.commit()
    return p


async def make_orgs(db):
    """Clients A and B and partners P and Q."""
    orgs = [Client(name="Acme"), Client(name="Bravo"),
            Partner(name="Pack"), Partner(name="Quick")]
    db.add_all(orgs)
    await db.commit()
    return [o.id for o in orgs]


async def resolved(db, person):
    """The person's access, after checking that the batch resolver agrees."""
    access = await resolve_access(db, person.id)
    assert (await resolve_access_many(db, [person.id]))[person.id] == access
    return access


async def test_each_client_gets_what_the_role_there_grants(db):
    a, b, _p, _q = await make_orgs(db)
    p = await make_contact(db, ("client_owner", {"client_id": a}),
                           ("client_viewer", {"client_id": b}))
    access = await resolved(db, p)
    assert access.can_at("clients", "change", a) is True
    assert access.can_at("clients", "change", b) is False
    assert access.can_at("clients", "view", b) is True
    assert access.clients_with("clients", "change") == {a}
    assert access.clients_with("clients", "view") == {a, b}
    assert (access.rank_at(a), access.rank_at(b)) == (30, 10)
    assert access.org_ranks == {a: 30, b: 10}
    # "anywhere" keeps its meaning
    assert access.can("clients", "change") is True
    assert access.max_rank == 30 and access.client_ids == {a, b}
    # an organization the person has no role at
    assert access.can_at("clients", "view", _p) is False
    assert access.rank_at(_p) == 0


async def test_a_partner_role_says_nothing_about_a_client(db):
    a, _b, p_id, q_id = await make_orgs(db)
    p = await make_contact(db, ("vendor_owner", {"partner_id": p_id}),
                           ("vendor_viewer", {"partner_id": q_id}),
                           ("client_viewer", {"client_id": a}))
    access = await resolved(db, p)
    assert access.partners_with("partners", "change") == {p_id}
    assert access.partners_with("partners", "view") == {p_id, q_id}
    assert access.partners_with("workers", "view") == {p_id}
    assert access.can_at("clients", "change", a) is False
    # each organization shows only its own kind's resources
    assert access.can_at("partners", "view", a) is False
    assert access.can_at("clients", "view", p_id) is False
    assert access.partners_with("clients", "view") == set()
    assert (access.rank_at(p_id), access.rank_at(q_id), access.rank_at(a)) == (30, 10, 10)


async def test_two_roles_at_one_client_add_up_there(db):
    a, b, _p, _q = await make_orgs(db)
    p = await make_contact(db, ("client_viewer", {"client_id": a}),
                           ("client_admin", {"client_id": a}),
                           ("client_viewer", {"client_id": b}))
    access = await resolved(db, p)
    assert access.can_at("clients", "change", a) is True
    assert access.can_at("clients", "change", b) is False
    assert access.rank_at(a) == 20


@pytest.mark.parametrize("allow", [True, False])
async def test_an_override_applies_at_every_client(db, allow):
    a, b, p_id, _q = await make_orgs(db)
    p = await make_contact(db, ("client_owner", {"client_id": a}),
                           ("client_viewer", {"client_id": b}),
                           ("vendor_owner", {"partner_id": p_id}),
                           overrides=[("clients", "change", allow)])
    access = await resolved(db, p)
    assert access.clients_with("clients", "change") == ({a, b} if allow else set())
    # it can't show clients to a partner role, and leaves partners alone
    assert access.can_at("clients", "change", p_id) is False
    assert access.partners_with("partners", "change") == {p_id}


async def test_a_gated_resource_is_gated_at_every_organization(db):
    a, b, _p, _q = await make_orgs(db)
    outsider = await make_contact(db, ("client_owner", {"client_id": a}),
                                  ("client_viewer", {"client_id": b}))
    member = await make_contact(db, ("client_owner", {"client_id": a}),
                                ("client_viewer", {"client_id": b}))
    group = AccessGroup(name="Finance")
    db.add(group)
    await db.flush()
    db.add(ResourceGroupGate(resource="clients", group_id=group.id))
    db.add(AccessGroupMember(group_id=group.id, person_id=member.id))
    await db.commit()
    gated = await resolved(db, outsider)
    assert gated.clients_with("clients", "view") == set()
    assert gated.clients_with("assets", "view") == {a, b}
    opened = await resolved(db, member)
    assert opened.clients_with("clients", "view") == {a, b}
    assert opened.clients_with("clients", "change") == {a}


async def test_a_high_role_at_one_client_opens_the_gate_there_only(db):
    """The rank that skips a group gate is the rank at that organization."""
    a, b, _p, _q = await make_orgs(db)
    p = await make_contact(db, ("client_owner", {"client_id": a}),
                           ("client_viewer", {"client_id": b}))
    group = AccessGroup(name="Finance")
    db.add(group)
    await db.flush()
    db.add(ResourceGroupGate(resource="clients", group_id=group.id))
    await db.execute(text("UPDATE roles SET rank = 60 WHERE name = 'client_owner'"))
    await db.commit()
    try:
        access = await resolved(db, p)
        assert access.clients_with("clients", "view") == {a}
    finally:
        await db.execute(text("UPDATE roles SET rank = 30 WHERE name = 'client_owner'"))
        await db.commit()


async def test_a_workers_own_role_does_not_count_at_a_partner(db):
    _a, _b, p_id, _q = await make_orgs(db)
    p = await make_contact(db, ("vendor_viewer", {"partner_id": p_id}), ("worker", {}))
    access = await resolved(db, p)
    assert access.partners_with("workers", "view") == set()
    assert access.self_can("workers", "view") is True
    assert access.self_can("partners", "view") is False
    assert access.can("workers", "view") is True


@pytest.mark.parametrize("own_role", ["worker", "external"])
async def test_a_role_of_ones_own_gives_no_rank_at_an_organization(db, own_role):
    """The rank at an organization is the one held there: a worker's or
    external's own role adds nothing to it."""
    a, b, p_id, _q = await make_orgs(db)
    p = await make_contact(db, (own_role, {}), ("client_individual", {"client_id": a}))
    access = await resolved(db, p)
    assert access.rank_at(a) == 8
    assert (access.rank_at(b), access.rank_at(p_id)) == (0, 0)


async def test_no_role_of_ones_own_means_no_self_permissions(db):
    _a, _b, p_id, _q = await make_orgs(db)
    p = await make_contact(db, ("vendor_owner", {"partner_id": p_id}))
    access = await resolved(db, p)
    assert access.self_perms == {}
    assert access.self_can("workers", "view") is False


async def test_a_global_actor_is_asked_as_before(db):
    a, b, p_id, _q = await make_orgs(db)
    p = await make_contact(db, ("staff", {}), ("client_viewer", {"client_id": a}))
    access = await resolved(db, p)
    for org_id in (a, b, p_id):
        assert access.can_at("clients", "change", org_id) is True
        assert access.rank_at(org_id) == 40
    assert access.can_at("settings", "change", a) is False
    # the client role still says what it grants at its own client
    assert access.clients_with("clients", "change") == set()
    assert access.clients_with("clients", "view") == {a}


async def test_the_matrix_preview_reaches_each_organization(db):
    a, b, _p, _q = await make_orgs(db)
    p = await make_contact(db, ("client_owner", {"client_id": a}),
                           ("client_viewer", {"client_id": b}))
    access = await resolve_access(db, p.id, role_grants_override={
        "client_viewer": {("clients", "change")}})
    assert access.clients_with("clients", "change") == {a, b}
    assert access.clients_with("clients", "view") == {a}
    assert access.clients_with("assets", "view") == {a}


async def test_the_matrix_decides_per_role_at_each_client(db):
    """`view` taken from the viewer role: gone at the client where the person
    is a viewer, kept where they are the owner."""
    a, b, _p, _q = await make_orgs(db)
    p = await make_contact(db, ("client_owner", {"client_id": a}),
                           ("client_viewer", {"client_id": b}))
    await db.execute(text("DELETE FROM role_permissions WHERE role = 'client_viewer' "
                          "AND resource = 'assets' AND action = 'view'"))
    await db.commit()
    access = await resolved(db, p)
    assert access.can("assets", "view") is True
    assert access.clients_with("assets", "view") == {a}
