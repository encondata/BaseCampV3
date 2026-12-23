from sqlalchemy import select, text

from serversherpa.access.resolver import AccessInfo, resolve_access
from serversherpa.access.scope import scope_conditions
from serversherpa.db.models import (
    Asset,
    Attachment,
    Client,
    ClientContactGroup,
    ClientGroup,
    Initiative,
    InitiativeAsset,
    Note,
    Partner,
    PermissionOverride,
    Person,
    PersonRole,
    WorkerProfile,
)
from serversherpa.notifications.access import visible_among, visible_rows
from tests.test_sites_api import make_login


async def test_global_actor_unrestricted(db):
    p = Person(first_name="A", last_name="Admin")
    db.add(p)
    await db.flush()
    db.add(PersonRole(person_id=p.id, role="admin"))
    await db.commit()
    access = await resolve_access(db, p.id)
    assert scope_conditions("workers", access, p.id) is None


async def test_partner_actor_sees_only_their_workers(db):
    pa, pb = Partner(name="VendA"), Partner(name="VendB")
    db.add_all([pa, pb])
    await db.flush()
    contact = Person(first_name="V", last_name="Contact")
    w1 = Person(first_name="W", last_name="One")
    w2 = Person(first_name="W", last_name="Two")
    db.add_all([contact, w1, w2])
    await db.flush()
    db.add(PersonRole(person_id=contact.id, role="vendor_admin", partner_id=pa.id))
    db.add(WorkerProfile(person_id=w1.id, partner_id=pa.id))
    db.add(WorkerProfile(person_id=w2.id, partner_id=pb.id))
    await db.commit()
    access = await resolve_access(db, contact.id)
    cond = scope_conditions("workers", access, contact.id)
    assert cond is not None
    rows = list(await db.scalars(select(WorkerProfile.person_id).where(cond)))
    assert rows == [w1.id]


async def test_self_actor_sees_own_worker_row(db):
    w1 = Person(first_name="W", last_name="One")
    w2 = Person(first_name="W", last_name="Two")
    db.add_all([w1, w2])
    await db.flush()
    db.add(PersonRole(person_id=w1.id, role="worker"))
    db.add(WorkerProfile(person_id=w1.id))
    db.add(WorkerProfile(person_id=w2.id))
    await db.commit()
    access = await resolve_access(db, w1.id)
    cond = scope_conditions("workers", access, w1.id)
    rows = list(await db.scalars(select(WorkerProfile.person_id).where(cond)))
    assert rows == [w1.id]


async def test_client_actor_scope_on_clients(db):
    ca, cb = Client(name="Acme"), Client(name="Bcme")
    db.add_all([ca, cb])
    await db.flush()
    contact = Person(first_name="C", last_name="Contact")
    db.add(contact)
    await db.flush()
    db.add(PersonRole(person_id=contact.id, role="client_viewer", client_id=ca.id))
    await db.commit()
    access = await resolve_access(db, contact.id)
    cond = scope_conditions("clients", access, contact.id)
    rows = list(await db.scalars(select(Client.id).where(cond)))
    assert rows == [ca.id]


async def test_client_anchored_actor_has_no_self_anchor_on_users(db):
    """SCOPE_COLUMNS["users"] only ever carries a `self` key. A person whose
    only grant is client-anchored (no `self` anchor) must get sa.false() —
    an empty directory, never the whole one — even if `users:view` were
    ever true for them (e.g. via a per-person override)."""
    c = Client(name="Acme")
    db.add(c)
    await db.flush()
    contact = Person(first_name="C", last_name="Contact")
    other = Person(first_name="O", last_name="Other")
    db.add_all([contact, other])
    await db.flush()
    db.add(PersonRole(person_id=contact.id, role="client_viewer", client_id=c.id))
    await db.commit()
    access = await resolve_access(db, contact.id)
    assert "self" not in access.anchors
    cond = scope_conditions("users", access, contact.id)
    assert cond is not None  # not unrestricted
    rows = list(await db.scalars(select(Person.id).where(cond)))
    assert rows == []  # sa.false() -> empty, not the whole directory


async def test_self_anchored_actor_sees_only_own_person_row_on_users(db):
    """A worker (self-anchored) with `users:view` (only ever by override) sees
    only their own row via the `self` scope key — never the full directory."""
    w1 = Person(first_name="W", last_name="One")
    w2 = Person(first_name="W", last_name="Two")
    db.add_all([w1, w2])
    await db.flush()
    db.add(PersonRole(person_id=w1.id, role="worker"))
    await db.commit()
    access = await resolve_access(db, w1.id)
    assert "self" in access.anchors and not access.is_global
    # the worker role doesn't grant users:view, so not even their own row
    assert await _seen(db, Person.id, "users", w1) == set()
    db.add(PermissionOverride(person_id=w1.id, resource="users", action="view",
                              allow=True))
    await db.commit()
    access = await resolve_access(db, w1.id)
    cond = scope_conditions("users", access, w1.id)
    assert cond is not None
    rows = list(await db.scalars(select(Person.id).where(cond)))
    assert rows == [w1.id]


# ── each role counts only at its own organization (SS-675) ──────────


async def _contact(db, *grants):
    """A person with `grants` [(role, {"client_id": ...})]."""
    p = Person(first_name="C", last_name="Contact")
    db.add(p)
    await db.flush()
    for role, anchor in grants:
        db.add(PersonRole(person_id=p.id, role=role, **anchor))
    await db.commit()
    return p


async def _seen(db, column, resource, person, action="view"):
    """The ids of `column`'s table the person's scope lets through."""
    access = await resolve_access(db, person.id)
    cond = scope_conditions(resource, access, person.id, action)
    assert cond is not None
    return set(await db.scalars(select(column).where(cond)))


async def _take_view(db, role, resource):
    await db.execute(text("DELETE FROM role_permissions WHERE role = :role "
                          "AND resource = :res AND action = 'view'"),
                     {"role": role, "res": resource})
    await db.commit()


async def test_each_action_is_scoped_by_the_role_at_that_client(db):
    ca, cb = Client(name="Acme"), Client(name="Bcme")
    db.add_all([ca, cb, Client(name="Ccme")])
    await db.flush()
    p = await _contact(db, ("client_owner", {"client_id": ca.id}),
                       ("client_viewer", {"client_id": cb.id}))
    assert await _seen(db, Client.id, "clients", p) == {ca.id, cb.id}
    assert await _seen(db, Client.id, "clients", p, "change") == {ca.id}
    assert await _seen(db, Client.id, "clients", p, "delete") == set()


async def test_view_taken_from_a_role_hides_only_its_own_clients_rows(db):
    ca, cb = Client(name="Acme"), Client(name="Bcme")
    db.add_all([ca, cb])
    await db.flush()
    rows = {}
    for c in (ca, cb):
        asset = Asset(name=c.name, serial_number=c.name, client_id=c.id)
        move = Initiative(name=c.name, initiative_type="move", sub_type="migration",
                          client_id=c.id)
        db.add_all([asset, move])
        await db.flush()
        rows[c.id] = (asset.id, move.id)
    p = await _contact(db, ("client_owner", {"client_id": ca.id}),
                       ("client_viewer", {"client_id": cb.id}))
    assert await _seen(db, Asset.id, "assets", p) == {rows[ca.id][0], rows[cb.id][0]}

    await _take_view(db, "client_viewer", "assets")
    assert await _seen(db, Asset.id, "assets", p) == {rows[ca.id][0]}
    assert await _seen(db, Initiative.id, "initiatives", p) == {
        rows[ca.id][1], rows[cb.id][1]}
    await _take_view(db, "client_viewer", "initiatives")
    assert await _seen(db, Initiative.id, "initiatives", p) == {rows[ca.id][1]}


async def test_client_groups_apply_to_the_clients_that_are_left(db):
    """An individual at B keeps only their groups' assets there; once the
    role loses assets:view, not even those."""
    ca, cb = Client(name="Acme"), Client(name="Bcme")
    db.add_all([ca, cb])
    await db.flush()
    group = ClientGroup(client_id=cb.id, name="Platform", name_key="platform")
    move = Initiative(name="B move", initiative_type="move", sub_type="migration",
                      client_id=cb.id)
    ours = Asset(name="a", serial_number="a", client_id=ca.id)
    mine = Asset(name="b1", serial_number="b1", client_id=cb.id)
    not_mine = Asset(name="b2", serial_number="b2", client_id=cb.id)
    db.add_all([group, move, ours, mine, not_mine])
    await db.flush()
    db.add_all([
        InitiativeAsset(initiative_id=move.id, asset_id=mine.id, owner="Platform",
                        owner_group_id=group.id),
        InitiativeAsset(initiative_id=move.id, asset_id=not_mine.id, owner="Other")])
    p = await _contact(db, ("client_owner", {"client_id": ca.id}),
                       ("client_individual", {"client_id": cb.id}))
    db.add(ClientContactGroup(person_id=p.id, client_id=cb.id, group_id=group.id))
    await db.commit()
    assert await _seen(db, Asset.id, "assets", p) == {ours.id, mine.id}
    await _take_view(db, "client_individual", "assets")
    assert await _seen(db, Asset.id, "assets", p) == {ours.id}


async def _workers_of(db, partner, *names):
    people = [Person(first_name=n, last_name="Worker") for n in names]
    db.add_all(people)
    await db.flush()
    db.add_all([WorkerProfile(person_id=w.id, partner_id=partner.id) for w in people])
    db.add_all([PersonRole(person_id=w.id, role="worker") for w in people])
    await db.flush()
    return people


async def test_a_vendor_viewer_who_is_a_worker_sees_their_own_row_only(db):
    """The worker role shows a worker themself. It doesn't show a vendor
    viewer, whose own role has no workers:view, that partner's workers."""
    partner = Partner(name="VendA")
    db.add(partner)
    await db.flush()
    me, _other = await _workers_of(db, partner, "Me", "Other")
    db.add(PersonRole(person_id=me.id, role="vendor_viewer", partner_id=partner.id))
    await db.commit()
    assert await _seen(db, WorkerProfile.person_id, "workers", me) == {me.id}


async def test_a_vendor_admin_who_is_a_worker_elsewhere_sees_both(db):
    pa, pb = Partner(name="VendA"), Partner(name="VendB")
    db.add_all([pa, pb])
    await db.flush()
    me, _mate = await _workers_of(db, pb, "Me", "Mate")
    [supplied] = await _workers_of(db, pa, "Supplied")
    db.add(PersonRole(person_id=me.id, role="vendor_admin", partner_id=pa.id))
    await db.commit()
    assert await _seen(db, WorkerProfile.person_id, "workers", me) == {me.id, supplied.id}


async def test_the_own_row_needs_the_own_role_to_grant_the_action(db):
    """`self` alone opens nothing: the worker role grants workers:view, not
    workers:change, and an override for the person changes that."""
    partner = Partner(name="VendA")
    db.add(partner)
    await db.flush()
    [me] = await _workers_of(db, partner, "Me")
    await db.commit()
    assert await _seen(db, WorkerProfile.person_id, "workers", me) == {me.id}
    assert await _seen(db, WorkerProfile.person_id, "workers", me, "change") == set()
    db.add(PermissionOverride(person_id=me.id, resource="workers", action="change",
                              allow=True))
    await db.commit()
    assert await _seen(db, WorkerProfile.person_id, "workers", me, "change") == {me.id}


async def test_an_organization_without_known_permissions_shows_nothing(db):
    """An AccessInfo that names a client but not what the role there allows
    is refused, not trusted."""
    ca = Client(name="Acme")
    db.add(ca)
    await db.commit()
    access = AccessInfo(perms={"clients": {"view": True}}, anchors={"client", "self"},
                        client_ids={ca.id})
    p = await _contact(db)
    for resource, column in (("clients", Client.id), ("workers", WorkerProfile.person_id)):
        cond = scope_conditions(resource, access, p.id)
        assert set(await db.scalars(select(column).where(cond))) == set()


async def test_every_surface_follows_the_role_at_each_client(client, db):
    """An owner at A who is a viewer at B sees both. With `view` taken from
    the viewer role, B is gone from the lists, the pages, search, notes,
    files and notifications, and A is untouched."""
    orgs = [Client(name="Zed Acme"), Client(name="Zed Bravo")]
    db.add_all(orgs)
    await db.flush()
    things = {}      # client id -> its move and asset
    for org in orgs:
        move = Initiative(name=f"{org.name} move", initiative_type="move",
                          sub_type="migration", client_id=org.id)
        asset = Asset(name=f"{org.name} server", serial_number=org.name, client_id=org.id)
        db.add_all([move, asset])
        await db.flush()
        db.add(InitiativeAsset(initiative_id=move.id, asset_id=asset.id))
        for kind, row in (("client", org), ("initiative", move), ("asset", asset)):
            db.add(Note(entity_type=kind, entity_id=row.id, body="hello"))
            db.add(Attachment(entity_type=kind, entity_id=row.id, kind="document",
                              storage_key=f"k/{row.id}", filename="f.txt",
                              content_type="text/plain", size_bytes=1))
        things[org.id] = (move, asset)
    a, b = orgs
    person = await _contact(db, ("client_owner", {"client_id": a.id}),
                            ("client_viewer", {"client_id": b.id}))
    hdrs = await make_login(db, client, person, "both@test.example.com")

    async def get(url):
        return await client.get(url, headers=hdrs)

    async def seen() -> dict[str, set]:
        """Which of the two clients each surface shows something of."""
        out = {}
        for path, pick in (("clients", lambda o: o), ("initiatives", lambda o: things[o.id][0]),
                           ("assets", lambda o: things[o.id][1])):
            ids = {r["id"] for r in (await get(f"/{path}")).json()}
            out[path] = {o.name for o in orgs if str(pick(o).id) in ids}
            out[f"{path} page"] = {o.name for o in orgs if (
                await get(f"/{path}/{pick(o).id}")).status_code == 200}
            for surface in ("notes", "attachments"):
                kind = path.removesuffix("s")
                shown = set()
                for o in orgs:
                    resp = await get(f"/{surface}?entity_type={kind}&entity_id={pick(o).id}")
                    assert resp.status_code in (200, 404), resp.text
                    if resp.status_code == 200:
                        assert len(resp.json()) == 1
                        shown.add(o.name)
                out[f"{kind} {surface}"] = shown
        hits = {r["id"] for r in (await get("/search?q=Zed")).json()["results"]}
        for i, kind in ((None, "client"), (0, "move"), (1, "asset")):
            out[f"search {kind}"] = {o.name for o in orgs if str(
                (o if i is None else things[o.id][i]).id) in hits}
        for i, kind in ((0, "initiative"), (1, "asset")):
            theirs = (await visible_among(db, kind, [things[o.id][i].id for o in orgs],
                                          [person.id])).get(person.id, frozenset())
            out[f"notified {kind}"] = {o.name for o in orgs if things[o.id][i].id in theirs}
        rows = (await visible_rows(
            db, [(asset.id, move.id) for move, asset in things.values()],
            [person.id])).get(person.id, frozenset())
        out["notified row"] = {o.name for o in orgs
                               if (things[o.id][1].id, things[o.id][0].id) in rows}
        return out

    both = {a.name, b.name}
    before = await seen()
    assert {surface: names for surface, names in before.items() if names != both} == {}
    for resource in ("clients", "initiatives", "assets"):
        await _take_view(db, "client_viewer", resource)
    after = await seen()
    assert {surface: names for surface, names in after.items() if names != {a.name}} == {}
