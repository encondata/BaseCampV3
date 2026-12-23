"""Stakeholders: client/partner CRUD, contacts as scoped role grants."""

import uuid

import pytest
from sqlalchemy import select, text

from serversherpa.config import get_settings
from serversherpa.db.models import (
    AuditLog,
    ContactProfile,
    PermissionOverride,
    Person,
    PersonRole,
    UserAccount,
)
from serversherpa.security.passwords import hash_password
from tests.test_sites_api import make_login

PW = "CorrectHorse9!"


async def _headers(client, email="alice@test.example.com"):
    resp = await client.post("/auth/login", json={"email": email, "password": PW})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _mk_person(db, first="Carl", last="Contact", email=None):
    person = Person(first_name=first, last_name=last, email=email)
    db.add(person)
    await db.commit()
    return person


async def test_client_crud_cycle(client, seeded_user):
    headers = await _headers(client)

    resp = await client.post("/clients", headers=headers, json={
        "name": "Acme Datacenters", "code": "ACME", "tier": "preferred",
        "city": "Las Vegas", "region": "NV", "website": "https://acme.example.com",
    })
    assert resp.status_code == 201
    body = resp.json()
    assert body["name"] == "Acme Datacenters"
    assert body["tier"] == "preferred"
    assert body["status"] == "active"
    assert body["contact_count"] == 0
    org_id = body["id"]

    # duplicate name rejected
    resp = await client.post("/clients", headers=headers,
                             json={"name": "acme datacenters"})
    assert resp.status_code == 409

    # update + manager assignment
    me = (await client.get("/auth/me/profile", headers=headers)).json()
    resp = await client.patch(f"/clients/{org_id}", headers=headers, json={
        "status": "inactive", "account_manager_id": me["id"]})
    assert resp.status_code == 200
    assert resp.json()["status"] == "inactive"
    assert resp.json()["account_manager"]["display_name"] == "Alice Anderson"

    # archive / unarchive
    assert (await client.post(f"/clients/{org_id}/archive",
                              headers=headers)).status_code == 204
    listing = (await client.get("/clients", headers=headers)).json()
    assert listing[0]["archived_at"] is not None
    assert (await client.post(f"/clients/{org_id}/unarchive",
                              headers=headers)).status_code == 204


async def test_client_contacts_are_scoped_grants(client, seeded_user, db):
    headers = await _headers(client)
    org = (await client.post("/clients", headers=headers,
                             json={"name": "Acme"})).json()
    person = await _mk_person(db, email="carl@acme.example.com")

    resp = await client.post(f"/clients/{org['id']}/contacts", headers=headers,
                             json={"person_id": str(person.id)})
    assert resp.status_code == 201
    # duplicate add → 409
    resp = await client.post(f"/clients/{org['id']}/contacts", headers=headers,
                             json={"person_id": str(person.id)})
    assert resp.status_code == 409

    contacts = (await client.get(f"/clients/{org['id']}/contacts",
                                 headers=headers)).json()
    assert [c["display_name"] for c in contacts] == ["Carl Contact"]
    assert contacts[0]["has_account"] is False

    # the grant is a real person_roles row scoped to the client
    listing = (await client.get("/clients", headers=headers)).json()
    assert listing[0]["contact_count"] == 1

    # remove → revoked (history kept), count drops
    resp = await client.delete(
        f"/clients/{org['id']}/contacts/{person.id}", headers=headers)
    assert resp.status_code == 204
    contacts = (await client.get(f"/clients/{org['id']}/contacts",
                                 headers=headers)).json()
    assert contacts == []
    from sqlalchemy import func, select
    total = await db.scalar(select(func.count()).select_from(PersonRole)
                            .where(PersonRole.person_id == person.id))
    assert total == 1  # revoked row preserved


async def test_partner_with_type_and_vendor_contact(client, seeded_user, db):
    headers = await _headers(client)
    resp = await client.post("/partners", headers=headers, json={
        "name": "Northwind Staffing", "partner_types": ["staffing"]})
    assert resp.status_code == 201
    org = resp.json()
    assert org["partner_types"] == ["staffing"]

    person = await _mk_person(db, first="Wanda", last="Worker")
    assert (await client.post(f"/partners/{org['id']}/contacts", headers=headers,
                              json={"person_id": str(person.id)})).status_code == 201

    # vendor grant is partner-scoped in person_roles
    from sqlalchemy import select
    grant = (await db.scalars(select(PersonRole).where(
        PersonRole.person_id == person.id,
        PersonRole.revoked_at.is_(None)))).one()
    assert grant.role == "vendor_viewer"
    assert str(grant.partner_id) == org["id"]
    assert grant.client_id is None


async def test_people_picker_lists_unaccounted(client, seeded_user, db):
    await _mk_person(db, first="No", last="Account")
    headers = await _headers(client)
    people = (await client.get("/people", headers=headers)).json()
    names = {p["display_name"]: p["has_account"] for p in people}
    assert names["Alice Anderson"] is True
    assert names["No Account"] is False


async def test_worker_cannot_touch_stakeholders(client, seeded_user, db):
    person = Person(first_name="Wan", last_name="Worker",
                    email="wan@test.example.com")
    db.add(person)
    await db.flush()
    db.add(UserAccount(
        person_id=person.id, email="wan@test.example.com",
        password_hash=hash_password(
            PW, pepper=get_settings().password_pepper.get_secret_value())))
    db.add(PersonRole(person_id=person.id, role="worker"))
    await db.commit()

    headers = await _headers(client, email="wan@test.example.com")
    assert (await client.get("/clients", headers=headers)).status_code == 403
    assert (await client.post("/clients", headers=headers,
                              json={"name": "X"})).status_code == 403
    assert (await client.get("/people", headers=headers)).status_code == 403


async def test_search_finds_orgs(client, seeded_user):
    headers = await _headers(client)
    await client.post("/clients", headers=headers, json={"name": "Acme", "code": "ACM"})
    await client.post("/partners", headers=headers,
                      json={"name": "Northwind", "partner_types": ["staffing"]})
    body = (await client.get("/search?q=acm", headers=headers)).json()
    kinds = {(r["kind"], r["label"]) for r in body["results"]}
    assert ("client", "Acme") in kinds
    body = (await client.get("/search?q=northw", headers=headers)).json()
    assert ("partner", "Northwind") in {(r["kind"], r["label"]) for r in body["results"]}


async def test_partner_supplied_workers_list(client, seeded_user, db):
    headers = await _headers(client)
    partner = (await client.post("/partners", headers=headers, json={
        "name": "Northwind", "partner_types": ["staffing"]})).json()

    # a worker assigned to this partner
    w = await _mk_person(db, first="Wanda", last="Worker")
    db.add(PersonRole(person_id=w.id, role="worker"))
    await db.commit()
    await client.put(f"/workers/{w.id}/profile", headers=headers, json={
        "trade": "Packer", "level": "L3", "partner_id": partner["id"],
        "will_travel": False, "travel_region": "Gulf Coast",
        "travel_restrictions": "No flights"})

    # a direct-hire worker (no partner) — must NOT appear
    d = await _mk_person(db, first="Dee", last="Direct", email="dee2@test.example.com")
    db.add(PersonRole(person_id=d.id, role="worker"))
    await db.commit()
    await client.put(f"/workers/{d.id}/profile", headers=headers,
                     json={"trade": "Driver"})

    supplied = (await client.get(f"/partners/{partner['id']}/workers",
                                 headers=headers)).json()
    assert [x["display_name"] for x in supplied] == ["Wanda Worker"]
    assert supplied[0]["trade"] == "Packer"
    assert supplied[0]["level"] == "L3"
    # this route builds WorkerItem independently of workers.py:list_workers, and
    # OrgDirectory's rollup renders the chip straight from these two — a drift
    # here shows up as a blank chip, not an error
    assert supplied[0]["status_label"] == "Active"
    assert supplied[0]["status_color"] == "#178a4c"
    assert (supplied[0]["will_travel"], supplied[0]["travel_region"],
            supplied[0]["travel_restrictions"]) == (False, "Gulf Coast", "No flights")

    # unknown partner → 404
    import uuid
    assert (await client.get(f"/partners/{uuid.uuid4()}/workers",
                             headers=headers)).status_code == 404


async def _dev_headers(db, client, email="devlvl@test.example.com"):
    dev = Person(first_name="D", last_name="Ev", email=email)
    db.add(dev)
    await db.flush()
    db.add(UserAccount(
        person_id=dev.id, email=email,
        password_hash=hash_password(
            PW, pepper=get_settings().password_pepper.get_secret_value())))
    db.add(PersonRole(person_id=dev.id, role="developer"))
    await db.commit()
    return await _headers(client, email=email)


async def _partner_with_levelled_worker(client, db, headers, name, level):
    partner = (await client.post("/partners", headers=headers, json={
        "name": name, "partner_types": ["staffing"]})).json()
    w = await _mk_person(db, first="Lev", last=name.split()[0])
    db.add(PersonRole(person_id=w.id, role="worker"))
    await db.commit()
    await client.put(f"/workers/{w.id}/profile", headers=headers, json={
        "trade": "Tech", "level": level, "partner_id": partner["id"]})
    return partner, w


async def test_vendor_viewer_gets_level_colour_without_workers_view(
        client, seeded_user, db):
    """The supplied-workers panel is reachable with partners:view alone, but
    /worker-levels needs workers:view — which vendor_viewer does NOT hold
    (access/defaults.py:35; vendor_owner/vendor_admin do). So the badge colour
    has to ride in on the row: fetch the scale client-side instead and every
    level badge silently greys out to the fallback for exactly this actor,
    while the roster beside it renders fine. That is a regression from the
    hardcoded LEVEL_COLORS map this replaced, which needed no permission."""
    import uuid

    headers = await _headers(client)
    partner, _w = await _partner_with_levelled_worker(
        client, db, headers, "Viewer Staffing", "L3")

    viewer = await _mk_person(db, first="Vera", last="Viewer")
    db.add(PersonRole(person_id=viewer.id, role="vendor_viewer",
                      partner_id=uuid.UUID(partner["id"])))
    await db.commit()
    vhdrs = await make_login(db, client, viewer, "vera@partner.example.com")

    # the premise — if this ever starts passing, the fix above is moot and the
    # client-side fetch would have been fine after all
    assert (await client.get("/worker-levels", headers=vhdrs)).status_code == 403

    supplied = (await client.get(f"/partners/{partner['id']}/workers",
                                 headers=vhdrs)).json()
    assert [x["display_name"] for x in supplied] == ["Lev Viewer"]
    assert supplied[0]["level"] == "L3"
    assert supplied[0]["level_color"] == "#35e0c8"      # real, not grey
    assert supplied[0]["level_color"] != "#8a93a6"      # the fallback


async def test_both_worker_routes_agree_on_level_colour(client, seeded_user, db):
    """workers.py:list_workers and stakeholders.py:list_partner_workers build
    WorkerItem independently — the drift status/labels.py exists to close. Both
    must read the colour through the shared level_fields() helper.

    The edit is load-bearing, not decoration: LEVEL_HEX seeded worker_levels
    with the *same* values the old hardcoded LEVEL_COLORS map held, so asserting
    a canonical colour cannot tell a table read from a re-hardcoded map. Only a
    colour that has since MOVED discriminates."""
    headers = await _headers(client)
    partner, w = await _partner_with_levelled_worker(
        client, db, headers, "Drift Staffing", "L5")

    dev = await _dev_headers(db, client)
    assert (await client.patch("/worker-levels/L5", headers=dev,
                               json={"color": "#ff5733"})).status_code == 200

    listed = (await client.get("/workers", headers=headers)).json()
    supplied = (await client.get(f"/partners/{partner['id']}/workers",
                                 headers=headers)).json()
    mine = next(x for x in listed if x["person_id"] == str(w.id))
    theirs = next(x for x in supplied if x["person_id"] == str(w.id))

    assert mine["level"] == theirs["level"] == "L5"
    # agree with each other AND with the edit — a route that re-derived the
    # colour locally would still be sitting on L5's seeded #a78bfa
    assert mine["level_color"] == theirs["level_color"] == "#ff5733"


async def test_unleveled_worker_has_no_level_colour(client, seeded_user, db):
    """level is nullable — 'unleveled' is not an unknown level. It renders as a
    neutral chip with no colour, so level_color must be null rather than taking
    the fallback (mirroring sites.py's null site_type -> type_color)."""
    headers = await _headers(client)
    d = await _mk_person(db, first="Dee", last="Direct", email="dee3@test.example.com")
    db.add(PersonRole(person_id=d.id, role="worker"))
    await db.commit()
    await client.put(f"/workers/{d.id}/profile", headers=headers,
                     json={"trade": "Driver"})

    listed = (await client.get("/workers", headers=headers)).json()
    row = next(x for x in listed if x["person_id"] == str(d.id))
    assert row["level"] is None and row["level_color"] is None


async def test_partner_multiple_types(client, seeded_user):
    headers = await _headers(client)
    resp = await client.post("/partners", headers=headers, json={
        "name": "OmniCorp", "partner_types": ["staffing", "logistics"]})
    assert resp.status_code == 201
    assert resp.json()["partner_types"] == ["staffing", "logistics"]

    # edit to a different set
    pid = resp.json()["id"]
    resp = await client.patch(f"/partners/{pid}", headers=headers, json={
        "partner_types": ["logistics", "subcontractor", "consultant"]})
    assert resp.json()["partner_types"] == ["logistics", "subcontractor", "consultant"]

    # invalid type rejected
    resp = await client.post("/partners", headers=headers, json={
        "name": "Bad", "partner_types": ["staffing", "spaceships"]})
    assert resp.status_code == 422


async def test_patch_org_writes_audit_row(client, seeded_user, db):
    headers = await _headers(client)
    org = (await client.post("/clients", headers=headers,
                             json={"name": "Acme"})).json()

    resp = await client.patch(f"/clients/{org['id']}", headers=headers,
                              json={"status": "inactive"})
    assert resp.status_code == 200

    from sqlalchemy import select
    from serversherpa.db.models import AuditLog
    row = (await db.scalars(select(AuditLog).where(
        AuditLog.entity_type == "client",
        AuditLog.entity_id == org["id"],
        AuditLog.action == "update"))).one_or_none()
    assert row is not None                      # the audit row was committed
    assert row.changes["status"] == {"from": "active", "to": "inactive"}
    assert row.actor_person_id == seeded_user.id


async def test_contact_add_defaults_to_viewer_tier(client, seeded_user, db):
    headers = await _headers(client)
    org = (await client.post("/clients", headers=headers,
                             json={"name": "Acme"})).json()
    person = await _mk_person(db, email="carl@acme.example.com")

    resp = await client.post(f"/clients/{org['id']}/contacts", headers=headers,
                             json={"person_id": str(person.id)})
    assert resp.status_code == 201

    contacts = (await client.get(f"/clients/{org['id']}/contacts",
                                 headers=headers)).json()
    assert contacts[0]["tier"] == "viewer"

    from sqlalchemy import select
    grant = (await db.scalars(select(PersonRole).where(
        PersonRole.person_id == person.id,
        PersonRole.revoked_at.is_(None)))).one()
    assert grant.role == "client_viewer"


async def test_contact_add_with_explicit_tier(client, seeded_user, db):
    headers = await _headers(client)
    org = (await client.post("/partners", headers=headers, json={
        "name": "Northwind", "partner_types": ["staffing"]})).json()
    person = await _mk_person(db, first="Wanda", last="Worker")

    resp = await client.post(f"/partners/{org['id']}/contacts", headers=headers,
                             json={"person_id": str(person.id), "tier": "admin"})
    assert resp.status_code == 201

    contacts = (await client.get(f"/partners/{org['id']}/contacts",
                                 headers=headers)).json()
    assert contacts[0]["tier"] == "admin"

    from sqlalchemy import select
    grant = (await db.scalars(select(PersonRole).where(
        PersonRole.person_id == person.id,
        PersonRole.revoked_at.is_(None)))).one()
    assert grant.role == "vendor_admin"


async def test_contact_tier_change_revokes_and_grants_with_history(client, seeded_user, db):
    headers = await _headers(client)
    org = (await client.post("/clients", headers=headers,
                             json={"name": "Acme"})).json()
    person = await _mk_person(db, email="carl@acme.example.com")
    assert (await client.post(f"/clients/{org['id']}/contacts", headers=headers,
                              json={"person_id": str(person.id)})).status_code == 201

    resp = await client.patch(f"/clients/{org['id']}/contacts/{person.id}",
                              headers=headers, json={"tier": "admin"})
    assert resp.status_code == 200

    contacts = (await client.get(f"/clients/{org['id']}/contacts",
                                 headers=headers)).json()
    assert contacts[0]["tier"] == "admin"

    from sqlalchemy import func, select
    total = await db.scalar(select(func.count()).select_from(PersonRole)
                            .where(PersonRole.person_id == person.id))
    assert total == 2  # old revoked row preserved + new grant

    active = (await db.scalars(select(PersonRole).where(
        PersonRole.person_id == person.id,
        PersonRole.revoked_at.is_(None)))).one()
    assert active.role == "client_admin"

    revoked = (await db.scalars(select(PersonRole).where(
        PersonRole.person_id == person.id,
        PersonRole.revoked_at.is_not(None)))).one()
    assert revoked.role == "client_viewer"
    assert revoked.revoked_by == seeded_user.id

    from serversherpa.db.models import AuditLog
    row = (await db.scalars(select(AuditLog).where(
        AuditLog.entity_type == "client",
        AuditLog.entity_id == org["id"],
        AuditLog.action == "contact.tier"))).one()
    assert row.changes["tier"] == {"from": "viewer", "to": "admin"}


async def test_contact_tier_change_404_when_not_a_contact(client, seeded_user, db):
    headers = await _headers(client)
    org = (await client.post("/clients", headers=headers,
                             json={"name": "Acme"})).json()
    person = await _mk_person(db)

    resp = await client.patch(f"/clients/{org['id']}/contacts/{person.id}",
                              headers=headers, json={"tier": "admin"})
    assert resp.status_code == 404


async def test_contact_remove_revokes_whatever_tier_is_active(client, seeded_user, db):
    """A contact upgraded past the default viewer tier must still be
    removable — remove_contact must not hardcode the viewer role."""
    headers = await _headers(client)
    org = (await client.post("/clients", headers=headers,
                             json={"name": "Acme"})).json()
    person = await _mk_person(db, email="carl@acme.example.com")
    assert (await client.post(f"/clients/{org['id']}/contacts", headers=headers,
                              json={"person_id": str(person.id),
                                    "tier": "owner"})).status_code == 201

    resp = await client.delete(
        f"/clients/{org['id']}/contacts/{person.id}", headers=headers)
    assert resp.status_code == 204

    contacts = (await client.get(f"/clients/{org['id']}/contacts",
                                 headers=headers)).json()
    assert contacts == []


async def test_contact_add_rank_too_low_for_new_tier(client, seeded_user, db):
    from datetime import UTC, datetime

    from serversherpa.config import get_settings
    from serversherpa.db.models import Client
    from serversherpa.security.passwords import hash_password

    org = Client(name="Acme")
    db.add(org)
    await db.flush()
    owner = Person(first_name="Own", last_name="Er", email="owner@acme.example.com")
    db.add(owner)
    await db.flush()
    db.add(UserAccount(
        person_id=owner.id, email="owner@acme.example.com",
        password_hash=hash_password(
            PW, pepper=get_settings().password_pepper.get_secret_value()),
        password_updated_at=datetime.now(UTC)))
    db.add(PersonRole(person_id=owner.id, role="client_owner", client_id=org.id))
    await db.commit()

    resp = await client.post("/auth/login", json={
        "email": "owner@acme.example.com", "password": PW})
    hdrs = {"Authorization": f"Bearer {resp.json()['access_token']}"}

    target = await _mk_person(db, first="New", last="Contact",
                              email="newc@acme.example.com")
    resp = await client.post(f"/clients/{org.id}/contacts", headers=hdrs,
                             json={"person_id": str(target.id), "tier": "owner"})
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "rank_too_low"


async def test_contact_tier_change_rank_too_low_for_target(client, seeded_user, db):
    """Even when the new tier is within reach, changing the tier of a
    person whose current max rank the actor can't touch is blocked."""
    from datetime import UTC, datetime

    from serversherpa.config import get_settings
    from serversherpa.db.models import Client
    from serversherpa.security.passwords import hash_password

    org = Client(name="Acme")
    db.add(org)
    await db.flush()
    admin = Person(first_name="Ad", last_name="Min", email="admin@acme.example.com")
    db.add(admin)
    await db.flush()
    db.add(UserAccount(
        person_id=admin.id, email="admin@acme.example.com",
        password_hash=hash_password(
            PW, pepper=get_settings().password_pepper.get_secret_value()),
        password_updated_at=datetime.now(UTC)))
    db.add(PersonRole(person_id=admin.id, role="client_admin", client_id=org.id))
    await db.commit()

    # target already a viewer-tier contact of this org, but ALSO holds a
    # global "staff" role (rank 40) — above the client_admin actor's rank (20)
    target = Person(first_name="Hi", last_name="Rank", email="hirank@acme.example.com")
    db.add(target)
    await db.flush()
    db.add(PersonRole(person_id=target.id, role="client_viewer", client_id=org.id))
    db.add(PersonRole(person_id=target.id, role="staff"))
    await db.commit()

    resp = await client.post("/auth/login", json={
        "email": "admin@acme.example.com", "password": PW})
    hdrs = {"Authorization": f"Bearer {resp.json()['access_token']}"}

    resp = await client.patch(f"/clients/{org.id}/contacts/{target.id}",
                              headers=hdrs, json={"tier": "viewer"})
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "rank_too_low"


async def test_inline_created_person_can_be_linked_as_contact(client, seeded_user):
    headers = await _headers(client)
    org = (await client.post("/clients", headers=headers,
                             json={"name": "Acme"})).json()

    resp = await client.post("/users", headers=headers, json={
        "first_name": "Bare", "last_name": "Person",
        "create_account": False, "roles": []})
    assert resp.status_code == 201
    person_id = resp.json()["person_id"]

    resp = await client.post(f"/clients/{org['id']}/contacts", headers=headers,
                             json={"person_id": person_id, "tier": "admin"})
    assert resp.status_code == 201

    contacts = (await client.get(f"/clients/{org['id']}/contacts",
                                 headers=headers)).json()
    assert contacts[0]["tier"] == "admin"
    assert contacts[0]["has_account"] is False


async def test_contact_patch_metadata_upserts_org_title_and_functions(
    client, seeded_user, db,
):
    headers = await _headers(client)
    org = (await client.post("/clients", headers=headers,
                             json={"name": "Acme"})).json()
    person = await _mk_person(db, email="carl@acme.example.com")
    assert (await client.post(f"/clients/{org['id']}/contacts", headers=headers,
                              json={"person_id": str(person.id)})).status_code == 201

    resp = await client.patch(f"/clients/{org['id']}/contacts/{person.id}",
                              headers=headers,
                              json={"org_title": "  VP Sales  ",
                                    "functions": ["billing", "billing", " escalation "]})
    assert resp.status_code == 200
    body = resp.json()
    assert body["org_title"] == "VP Sales"                 # trimmed
    assert body["functions"] == ["billing", "escalation"]  # dedupe + trim, order kept
    assert body["tier"] == "viewer"                         # untouched

    contacts = (await client.get(f"/clients/{org['id']}/contacts",
                                 headers=headers)).json()
    assert contacts[0]["org_title"] == "VP Sales"
    assert contacts[0]["functions"] == ["billing", "escalation"]

    # a second PATCH updates the same row in place (upsert, not insert)
    from sqlalchemy import func, select
    from serversherpa.db.models import ContactProfile
    resp = await client.patch(f"/clients/{org['id']}/contacts/{person.id}",
                              headers=headers, json={"org_title": "Director"})
    assert resp.status_code == 200
    count = await db.scalar(select(func.count()).select_from(ContactProfile)
                            .where(ContactProfile.person_id == person.id))
    assert count == 1
    contacts = (await client.get(f"/clients/{org['id']}/contacts",
                                 headers=headers)).json()
    assert contacts[0]["org_title"] == "Director"
    assert contacts[0]["functions"] == ["billing", "escalation"]  # untouched by 2nd PATCH


async def test_contact_patch_org_title_null_clears(client, seeded_user, db):
    headers = await _headers(client)
    org = (await client.post("/clients", headers=headers,
                             json={"name": "Acme"})).json()
    person = await _mk_person(db, email="carl@acme.example.com")
    assert (await client.post(f"/clients/{org['id']}/contacts", headers=headers,
                              json={"person_id": str(person.id)})).status_code == 201
    await client.patch(f"/clients/{org['id']}/contacts/{person.id}",
                       headers=headers, json={"org_title": "VP Sales"})

    resp = await client.patch(f"/clients/{org['id']}/contacts/{person.id}",
                              headers=headers, json={"org_title": None})
    assert resp.status_code == 200
    assert resp.json()["org_title"] is None


async def test_contact_patch_functions_validation(client, seeded_user, db):
    headers = await _headers(client)
    org = (await client.post("/clients", headers=headers,
                             json={"name": "Acme"})).json()
    person = await _mk_person(db, email="carl@acme.example.com")
    assert (await client.post(f"/clients/{org['id']}/contacts", headers=headers,
                              json={"person_id": str(person.id)})).status_code == 201

    # empty-after-trim tag rejected
    resp = await client.patch(f"/clients/{org['id']}/contacts/{person.id}",
                              headers=headers, json={"functions": ["  "]})
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "invalid_functions"

    # over the 40-char per-tag cap rejected
    resp = await client.patch(f"/clients/{org['id']}/contacts/{person.id}",
                              headers=headers, json={"functions": ["x" * 41]})
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "invalid_functions"

    # over the 12-tag cap (after dedupe) rejected
    resp = await client.patch(
        f"/clients/{org['id']}/contacts/{person.id}", headers=headers,
        json={"functions": [f"tag{i}" for i in range(13)]})
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "invalid_functions"

    # exactly 12 distinct tags is fine
    resp = await client.patch(
        f"/clients/{org['id']}/contacts/{person.id}", headers=headers,
        json={"functions": [f"tag{i}" for i in range(12)]})
    assert resp.status_code == 200
    assert len(resp.json()["functions"]) == 12


async def test_contact_patch_functions_null_clears(client, seeded_user, db):
    headers = await _headers(client)
    org = (await client.post("/clients", headers=headers,
                             json={"name": "Acme"})).json()
    person = await _mk_person(db, email="carl@acme.example.com")
    assert (await client.post(f"/clients/{org['id']}/contacts", headers=headers,
                              json={"person_id": str(person.id)})).status_code == 201
    await client.patch(f"/clients/{org['id']}/contacts/{person.id}",
                       headers=headers, json={"functions": ["billing"]})

    resp = await client.patch(f"/clients/{org['id']}/contacts/{person.id}",
                              headers=headers, json={"functions": None})
    assert resp.status_code == 200
    assert resp.json()["functions"] == []

    contacts = (await client.get(f"/clients/{org['id']}/contacts",
                                 headers=headers)).json()
    assert contacts[0]["functions"] == []


async def test_contact_patch_functions_dedupe_is_case_insensitive(
    client, seeded_user, db,
):
    headers = await _headers(client)
    org = (await client.post("/clients", headers=headers,
                             json={"name": "Acme"})).json()
    person = await _mk_person(db, email="carl@acme.example.com")
    assert (await client.post(f"/clients/{org['id']}/contacts", headers=headers,
                              json={"person_id": str(person.id)})).status_code == 201

    resp = await client.patch(
        f"/clients/{org['id']}/contacts/{person.id}", headers=headers,
        json={"functions": ["Billing", "billing", "BILLING", "Escalation"]})
    assert resp.status_code == 200
    # first-seen casing wins, case-insensitive dedupe
    assert resp.json()["functions"] == ["Billing", "Escalation"]


async def test_contact_patch_writes_contact_update_audit_row(client, seeded_user, db):
    headers = await _headers(client)
    org = (await client.post("/clients", headers=headers,
                             json={"name": "Acme"})).json()
    person = await _mk_person(db, email="carl@acme.example.com")
    assert (await client.post(f"/clients/{org['id']}/contacts", headers=headers,
                              json={"person_id": str(person.id)})).status_code == 201

    resp = await client.patch(f"/clients/{org['id']}/contacts/{person.id}",
                              headers=headers,
                              json={"org_title": "VP Sales", "functions": ["billing"]})
    assert resp.status_code == 200

    from sqlalchemy import select
    from serversherpa.db.models import AuditLog
    row = (await db.scalars(select(AuditLog).where(
        AuditLog.entity_type == "client",
        AuditLog.entity_id == org["id"],
        AuditLog.action == "contact.update"))).one()
    assert row.changes["org_title"] == {"from": None, "to": "VP Sales"}
    assert row.changes["functions"] == {"from": [], "to": ["billing"]}
    assert row.actor_person_id == seeded_user.id


async def test_contact_patch_tier_and_metadata_together_writes_both_audit_rows(
    client, seeded_user, db,
):
    headers = await _headers(client)
    org = (await client.post("/clients", headers=headers,
                             json={"name": "Acme"})).json()
    person = await _mk_person(db, email="carl@acme.example.com")
    assert (await client.post(f"/clients/{org['id']}/contacts", headers=headers,
                              json={"person_id": str(person.id)})).status_code == 201

    resp = await client.patch(
        f"/clients/{org['id']}/contacts/{person.id}", headers=headers,
        json={"tier": "admin", "org_title": "VP Sales"})
    assert resp.status_code == 200
    assert resp.json()["tier"] == "admin"
    assert resp.json()["org_title"] == "VP Sales"

    from sqlalchemy import select
    from serversherpa.db.models import AuditLog
    actions = {row.action for row in (await db.scalars(select(AuditLog).where(
        AuditLog.entity_type == "client", AuditLog.entity_id == org["id"])))}
    assert "contact.tier" in actions
    assert "contact.update" in actions


async def test_contact_patch_metadata_only_no_op_writes_no_audit_row(
    client, seeded_user, db,
):
    """A PATCH with unset/matching values shouldn't fabricate an audit row
    (mirrors the empty-diff-skip convention used elsewhere in the app)."""
    headers = await _headers(client)
    org = (await client.post("/clients", headers=headers,
                             json={"name": "Acme"})).json()
    person = await _mk_person(db, email="carl@acme.example.com")
    assert (await client.post(f"/clients/{org['id']}/contacts", headers=headers,
                              json={"person_id": str(person.id)})).status_code == 201

    resp = await client.patch(f"/clients/{org['id']}/contacts/{person.id}",
                              headers=headers, json={})
    assert resp.status_code == 200

    from sqlalchemy import func, select
    from serversherpa.db.models import AuditLog
    count = await db.scalar(select(func.count()).select_from(AuditLog).where(
        AuditLog.entity_type == "client", AuditLog.entity_id == org["id"],
        AuditLog.action.in_(("contact.tier", "contact.update"))))
    assert count == 0


async def test_contact_patch_metadata_only_still_enforces_target_rank_rule(
    client, seeded_user, db,
):
    """Rank rules apply only when tier changes per the design spec — but a
    metadata-only edit must still respect the target-person rank rule."""
    from datetime import UTC, datetime

    from serversherpa.config import get_settings
    from serversherpa.db.models import Client
    from serversherpa.security.passwords import hash_password

    org = Client(name="Acme")
    db.add(org)
    await db.flush()
    admin = Person(first_name="Ad", last_name="Min", email="admin@acme.example.com")
    db.add(admin)
    await db.flush()
    db.add(UserAccount(
        person_id=admin.id, email="admin@acme.example.com",
        password_hash=hash_password(
            PW, pepper=get_settings().password_pepper.get_secret_value()),
        password_updated_at=datetime.now(UTC)))
    db.add(PersonRole(person_id=admin.id, role="client_admin", client_id=org.id))
    await db.commit()

    target = Person(first_name="Hi", last_name="Rank", email="hirank@acme.example.com")
    db.add(target)
    await db.flush()
    db.add(PersonRole(person_id=target.id, role="client_viewer", client_id=org.id))
    db.add(PersonRole(person_id=target.id, role="staff"))  # rank 40 > client_admin's 20
    await db.commit()

    resp = await client.post("/auth/login", json={
        "email": "admin@acme.example.com", "password": PW})
    hdrs = {"Authorization": f"Bearer {resp.json()['access_token']}"}

    resp = await client.patch(f"/clients/{org.id}/contacts/{target.id}",
                              headers=hdrs, json={"org_title": "VP Sales"})
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "rank_too_low"


async def test_contact_delete_removes_contact_profile_row(client, seeded_user, db):
    headers = await _headers(client)
    org = (await client.post("/clients", headers=headers,
                             json={"name": "Acme"})).json()
    person = await _mk_person(db, email="carl@acme.example.com")
    assert (await client.post(f"/clients/{org['id']}/contacts", headers=headers,
                              json={"person_id": str(person.id)})).status_code == 201
    await client.patch(f"/clients/{org['id']}/contacts/{person.id}",
                       headers=headers, json={"org_title": "VP Sales"})

    from sqlalchemy import func, select
    from serversherpa.db.models import ContactProfile
    count_before = await db.scalar(select(func.count()).select_from(ContactProfile)
                                   .where(ContactProfile.person_id == person.id))
    assert count_before == 1

    resp = await client.delete(f"/clients/{org['id']}/contacts/{person.id}",
                               headers=headers)
    assert resp.status_code == 204

    count_after = await db.scalar(select(func.count()).select_from(ContactProfile)
                                  .where(ContactProfile.person_id == person.id))
    assert count_after == 0

    # re-adding the contact starts with clean metadata (no leftover title/tags)
    assert (await client.post(f"/clients/{org['id']}/contacts", headers=headers,
                              json={"person_id": str(person.id)})).status_code == 201
    contacts = (await client.get(f"/clients/{org['id']}/contacts",
                                 headers=headers)).json()
    assert contacts[0]["org_title"] is None
    assert contacts[0]["functions"] == []


async def test_client_contact_sees_only_their_org(client, db, seeded_user):
    from serversherpa.config import get_settings
    from serversherpa.db.models import Client, Person, PersonRole, UserAccount
    from serversherpa.security.passwords import hash_password
    from datetime import UTC, datetime

    ca, cb = Client(name="Acme"), Client(name="Bcme")
    db.add_all([ca, cb])
    await db.flush()
    contact = Person(first_name="C", last_name="Contact",
                     email="contact@acme.example.com")
    db.add(contact)
    await db.flush()
    db.add(UserAccount(person_id=contact.id, email="contact@acme.example.com",
                       password_hash=hash_password(
                           "CorrectHorse9!",
                           pepper=get_settings().password_pepper.get_secret_value()),
                       password_updated_at=datetime.now(UTC)))
    db.add(PersonRole(person_id=contact.id, role="client_viewer", client_id=ca.id))
    await db.commit()

    resp = await client.post("/auth/login", json={
        "email": "contact@acme.example.com", "password": "CorrectHorse9!"})
    hdrs = {"Authorization": f"Bearer {resp.json()['access_token']}"}

    listing = (await client.get("/clients", headers=hdrs)).json()
    names = {c["name"] for c in listing}
    assert names == {"Acme"}                       # scoped list
    resp = await client.get(f"/clients/{cb.id}", headers=hdrs)
    assert resp.status_code == 404                 # out-of-scope detail = 404
    resp = await client.get("/partners", headers=hdrs)
    assert resp.status_code == 403                 # no partners:view


async def test_partner_type_vocabulary(client, seeded_user, db):
    """partner_types is now an admin-editable status_values vocabulary,
    not a hardcoded Literal — validated against status_values on write."""
    headers = await _headers(client)

    resp = await client.post("/partners", headers=headers, json={
        "name": "Tech Co", "partner_types": ["tech"]})
    assert resp.status_code == 201, resp.text
    assert resp.json()["partner_types"] == ["tech"]
    pid = resp.json()["id"]

    resp = await client.post("/partners", headers=headers, json={
        "name": "Bad Co", "partner_types": ["hovercraft"]})
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["code"] == "unknown_partner_type"
    assert resp.json()["detail"]["values"] == ["hovercraft"]

    # the five keys that already existed before this migration still work
    resp = await client.post("/partners", headers=headers, json={
        "name": "Legacy Co",
        "partner_types": ["staffing", "logistics", "subcontractor",
                          "consultant", "other"]})
    assert resp.status_code == 201, resp.text
    assert resp.json()["partner_types"] == [
        "staffing", "logistics", "subcontractor", "consultant", "other"]

    resp = await client.patch(f"/partners/{pid}", headers=headers, json={
        "partner_types": ["hovercraft"]})
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["code"] == "unknown_partner_type"

    # the Variables page usage counter must see partner_types the same way
    # it sees initiatives.shipping_types — via unnest() on a text[] column
    dev = Person(first_name="D", last_name="Dev")
    db.add(dev)
    await db.flush()
    db.add(PersonRole(person_id=dev.id, role="developer"))
    await db.commit()
    dev_headers = await make_login(db, client, dev, "dev@test.example.com")

    resp = await client.get("/status-values", headers=dev_headers)
    assert resp.status_code == 200, resp.text
    by_key = {r["key"]: r for r in resp.json() if r["record_type"] == "partner_type"}
    assert len(by_key) == 7
    assert by_key["tech"]["usage_count"] == 1
    assert by_key["cable"]["usage_count"] == 0
    assert by_key["staffing"]["usage_count"] == 1


async def test_partner_has_no_tier_but_records_service_region(client, seeded_user):
    """Partners dropped tier in favor of a freeform service_region. Creating
    one without tier succeeds (tier comes back None), sending tier is
    rejected outright, and service_region round-trips through create and
    patch — including '' normalizing to NULL."""
    headers = await _headers(client)

    resp = await client.post("/partners", headers=headers, json={"name": "Southline Corp"})
    assert resp.status_code == 201, resp.text
    org = resp.json()
    assert org["tier"] is None
    assert org["service_region"] is None
    pid = org["id"]

    # sending tier to a partner is rejected, not silently ignored
    resp = await client.post("/partners", headers=headers,
                             json={"name": "Bad Tier Co", "tier": "standard"})
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["code"] == "tier_not_allowed"

    resp = await client.patch(f"/partners/{pid}", headers=headers, json={"tier": "preferred"})
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["code"] == "tier_not_allowed"

    # service_region accepts any freeform string and round-trips
    resp = await client.patch(f"/partners/{pid}", headers=headers,
                              json={"service_region": "Southeast US"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["service_region"] == "Southeast US"

    listed = (await client.get("/partners", headers=headers)).json()
    row = next(r for r in listed if r["id"] == pid)
    assert row["service_region"] == "Southeast US"
    assert row["tier"] is None

    # '' normalizes to NULL
    resp = await client.patch(f"/partners/{pid}", headers=headers,
                              json={"service_region": ""})
    assert resp.status_code == 200, resp.text
    assert resp.json()["service_region"] is None

    # can be set directly on create too
    resp = await client.post("/partners", headers=headers, json={
        "name": "Northline Corp", "service_region": "Pacific Northwest"})
    assert resp.status_code == 201, resp.text
    assert resp.json()["service_region"] == "Pacific Northwest"


async def test_client_tier_unchanged_and_rejects_service_region(client, seeded_user):
    """Clients keep tier exactly as before; sending service_region to a
    client is rejected the same way tier is rejected for partners."""
    headers = await _headers(client)

    resp = await client.post("/clients", headers=headers, json={"name": "Acme West"})
    assert resp.status_code == 201, resp.text
    org = resp.json()
    assert org["tier"] == "standard"     # unchanged default behavior
    assert org["service_region"] is None
    cid = org["id"]

    resp = await client.patch(f"/clients/{cid}", headers=headers, json={"tier": "strategic"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["tier"] == "strategic"

    # tier still required (cannot be nulled) for clients
    resp = await client.patch(f"/clients/{cid}", headers=headers, json={"tier": None})
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["code"] == "tier_required"

    # sending service_region to a client is rejected outright
    resp = await client.post("/clients", headers=headers,
                             json={"name": "Bad Region Co", "service_region": "Midwest"})
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["code"] == "service_region_not_allowed"

    resp = await client.patch(f"/clients/{cid}", headers=headers,
                              json={"service_region": "Midwest"})
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["code"] == "service_region_not_allowed"


async def test_partner_service_region_change_is_audited(client, seeded_user, db):
    from sqlalchemy import select

    from serversherpa.db.models import AuditLog

    headers = await _headers(client)
    org = (await client.post("/partners", headers=headers,
                             json={"name": "Auditable Partners"})).json()

    resp = await client.patch(f"/partners/{org['id']}", headers=headers,
                              json={"service_region": "New England"})
    assert resp.status_code == 200, resp.text

    row = (await db.scalars(select(AuditLog).where(
        AuditLog.entity_type == "partner", AuditLog.entity_id == org["id"],
        AuditLog.action == "update"))).one()
    assert row.changes["service_region"] == {"from": None, "to": "New England"}


# ── website URLs (XSS guard) ─────────────────────────────────────────

async def test_website_normalized_scheme_added_when_missing(client, seeded_user):
    headers = await _headers(client)

    resp = await client.post("/clients", headers=headers,
                             json={"name": "Bare Domain Co", "website": "example.com"})
    assert resp.status_code == 201, resp.text
    assert resp.json()["website"] == "https://example.com"


async def test_website_unchanged_when_scheme_present(client, seeded_user):
    headers = await _headers(client)

    resp = await client.post("/clients", headers=headers,
                             json={"name": "Full Url Co", "website": "https://example.com/x"})
    assert resp.status_code == 201, resp.text
    assert resp.json()["website"] == "https://example.com/x"


async def test_website_empty_string_and_null_cleared_to_null(client, seeded_user):
    headers = await _headers(client)

    org = (await client.post("/clients", headers=headers,
                             json={"name": "Clearable Co", "website": "https://a.example"})).json()
    resp = await client.patch(f"/clients/{org['id']}", headers=headers, json={"website": ""})
    assert resp.status_code == 200, resp.text
    assert resp.json()["website"] is None

    resp = await client.patch(f"/clients/{org['id']}", headers=headers, json={"website": None})
    assert resp.status_code == 200, resp.text
    assert resp.json()["website"] is None


async def test_website_javascript_scheme_rejected_422(client, seeded_user):
    headers = await _headers(client)

    resp = await client.post("/clients", headers=headers,
                             json={"name": "Evil Co", "website": "javascript:alert(1)"})
    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    assert any("invalid_website" in d.get("msg", "") for d in detail)


async def test_website_javascript_scheme_rejected_on_patch(client, seeded_user):
    headers = await _headers(client)
    org = (await client.post("/clients", headers=headers,
                             json={"name": "Patchable Co"})).json()

    resp = await client.patch(f"/clients/{org['id']}", headers=headers,
                              json={"website": "javascript:alert(1)"})
    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    assert any("invalid_website" in d.get("msg", "") for d in detail)


async def test_website_no_netloc_rejected(client, seeded_user):
    headers = await _headers(client)

    resp = await client.post("/partners", headers=headers,
                             json={"name": "No Host Co", "website": "https://"})
    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    assert any("invalid_website" in d.get("msg", "") for d in detail)


# ── archive/unarchive require `delete`; org notes are internal-only ──────────

async def _anchored_login(db, client, role, email, **anchor):
    """A client_/vendor_ tier persona anchored to one org (client_id= or
    partner_id=) — the shape `test_notes_api.py` builds for its own-org
    checks."""
    person = Person(first_name="O", last_name="Wner")
    db.add(person)
    await db.flush()
    db.add(PersonRole(person_id=person.id, role=role, **anchor))
    await db.commit()
    return await make_login(db, client, person, email)


async def _staff_without(db, client, resource, action, email):
    """A global staff persona with every seeded `staff` permission except
    `resource`/`action`, revoked via a PermissionOverride (same helper shape
    as `test_trucks_api.py`)."""
    person = Person(first_name="Ch", last_name="Anger")
    db.add(person)
    await db.flush()
    db.add(PersonRole(person_id=person.id, role="staff"))
    db.add(PermissionOverride(person_id=person.id, resource=resource,
                              action=action, allow=False))
    await db.commit()
    return await make_login(db, client, person, email)


async def test_client_owner_cannot_archive_own_org(client, db, seeded_user):
    """`client_owner` holds `clients: (view, change)` but not `delete`, so
    archive/unarchive (soft delete) of its OWN org must be refused —
    previously both routes gated on `change`."""
    staff = await _headers(client)
    org = (await client.post("/clients", headers=staff,
                             json={"name": "Owned Co"})).json()
    owner = await _anchored_login(db, client, "client_owner",
                                  "owner-arch@test.example.com",
                                  client_id=org["id"])

    assert (await client.post(f"/clients/{org['id']}/archive",
                              headers=owner)).status_code == 403
    assert (await client.post(f"/clients/{org['id']}/unarchive",
                              headers=owner)).status_code == 403
    # not archived by the refused call; staff (holds delete) still can
    assert (await client.get(f"/clients/{org['id']}",
                             headers=staff)).json()["archived_at"] is None
    assert (await client.post(f"/clients/{org['id']}/archive",
                              headers=staff)).status_code == 204


async def test_vendor_owner_cannot_archive_own_partner(client, db, seeded_user):
    staff = await _headers(client)
    org = (await client.post("/partners", headers=staff,
                             json={"name": "Owned Logistics"})).json()
    vendor = await _anchored_login(db, client, "vendor_owner",
                                   "vendor-arch@test.example.com",
                                   partner_id=org["id"])

    assert (await client.post(f"/partners/{org['id']}/archive",
                              headers=vendor)).status_code == 403
    assert (await client.post(f"/partners/{org['id']}/unarchive",
                              headers=vendor)).status_code == 403
    assert (await client.post(f"/partners/{org['id']}/archive",
                              headers=staff)).status_code == 204


async def test_org_archive_requires_delete_not_just_change(client, db, seeded_user):
    """Both org routers: a global persona holding `change` but with `delete`
    revoked gets 403 on archive and unarchive; the default staff persona
    (holds delete) gets 204."""
    staff = await _headers(client)
    for prefix, resource in (("/clients", "clients"), ("/partners", "partners")):
        org = (await client.post(prefix, headers=staff,
                                 json={"name": f"Gated {resource}"})).json()
        changer = await _staff_without(db, client, resource, "delete",
                                       f"changer-{resource}@test.example.com")
        assert (await client.post(f"{prefix}/{org['id']}/archive",
                                  headers=changer)).status_code == 403
        assert (await client.post(f"{prefix}/{org['id']}/unarchive",
                                  headers=changer)).status_code == 403
        # `change` itself is intact for that persona
        assert (await client.patch(f"{prefix}/{org['id']}", headers=changer,
                                   json={"city": "Reno"})).status_code == 200
        assert (await client.post(f"{prefix}/{org['id']}/archive",
                                  headers=staff)).status_code == 204
        assert (await client.post(f"{prefix}/{org['id']}/unarchive",
                                  headers=staff)).status_code == 204


async def test_org_notes_redacted_for_scoped_actors(client, db, seeded_user):
    """`Organization.notes` is staff free text about the org; the org's own
    client/vendor contacts must not read it through the list or detail
    routes (the separate /notes API is gated per note by visibility)."""
    staff = await _headers(client)
    cases = (
        ("/clients", "client_owner", "client_id", "owner-notes2@test.example.com"),
        ("/partners", "vendor_admin", "partner_id", "vendor-notes2@test.example.com"),
    )
    for prefix, role, anchor_col, email in cases:
        org = (await client.post(prefix, headers=staff, json={
            "name": f"Noted {role}", "notes": "late payer — escalate to AM"})).json()
        assert org["notes"] == "late payer — escalate to AM"
        scoped = await _anchored_login(db, client, role, email,
                                       **{anchor_col: org["id"]})

        listing = (await client.get(prefix, headers=scoped)).json()
        assert [o["id"] for o in listing] == [org["id"]]
        assert listing[0]["notes"] is None

        detail = await client.get(f"{prefix}/{org['id']}", headers=scoped)
        assert detail.status_code == 200
        assert detail.json()["notes"] is None
        assert detail.json()["name"] == f"Noted {role}"   # the rest still renders

        # global staff still sees the notes on both routes
        assert (await client.get(f"{prefix}/{org['id']}",
                                 headers=staff)).json()["notes"] == "late payer — escalate to AM"
        assert [o["notes"] for o in (await client.get(prefix, headers=staff)).json()
                if o["id"] == org["id"]] == ["late payer — escalate to AM"]


async def test_scoped_org_contact_cannot_write_internal_notes(client, db, seeded_user):
    """The write-side twin of the redaction above: `client_owner` /
    `vendor_owner` hold `change` on their own org, but `Organization.notes`
    is staff-internal text they cannot read, so a PATCH that names `notes`
    (even as null) is refused outright with 403 `notes_internal` rather
    than blind-overwriting it. Other fields still save; staff still writes
    notes."""
    staff = await _headers(client)
    cases = (
        ("/clients", "client_owner", "client_id", "owner-notes3@test.example.com"),
        ("/partners", "vendor_owner", "partner_id", "vendor-notes3@test.example.com"),
    )
    for prefix, role, anchor_col, email in cases:
        org = (await client.post(prefix, headers=staff, json={
            "name": f"Noted write {role}", "notes": "staff only"})).json()
        scoped = await _anchored_login(db, client, role, email,
                                       **{anchor_col: org["id"]})

        for body in ({"notes": "x"}, {"notes": None}, {"phone": "555-0100", "notes": "x"}):
            resp = await client.patch(f"{prefix}/{org['id']}", headers=scoped, json=body)
            assert resp.status_code == 403, (role, body, resp.json())
            assert resp.json()["detail"]["code"] == "notes_internal"

        # nothing leaked through the refused writes — staff still reads the original
        staff_view = (await client.get(f"{prefix}/{org['id']}", headers=staff)).json()
        assert staff_view["notes"] == "staff only"
        assert staff_view["phone"] is None

        # a non-notes edit by the same scoped persona still saves (change intact)
        ok = await client.patch(f"{prefix}/{org['id']}", headers=scoped,
                                json={"phone": "555-0199"})
        assert ok.status_code == 200, ok.json()
        assert ok.json()["phone"] == "555-0199"
        assert ok.json()["notes"] is None   # and the response stays redacted

        # global staff still writes notes
        upd = await client.patch(f"{prefix}/{org['id']}", headers=staff,
                                 json={"notes": "updated by staff"})
        assert upd.status_code == 200
        assert upd.json()["notes"] == "updated by staff"


# ── what a client or vendor login may change on its own organization ─────────

async def _org_with_manager(client, staff, prefix, name, **fields):
    """An organization whose account manager is the seeded staff user."""
    me = (await client.get("/auth/me/profile", headers=staff)).json()
    resp = await client.post(prefix, headers=staff, json={
        "name": name, "account_manager_id": me["id"], **fields})
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _contact(db, role, first="Con", last="Tact", **anchor):
    """A person with no login who holds `role` on one organization."""
    person = Person(first_name=first, last_name=last)
    db.add(person)
    await db.flush()
    db.add(PersonRole(person_id=person.id, role=role, **anchor))
    await db.commit()
    return person.id


async def _active_roles(db, person_id):
    return sorted(await db.scalars(select(PersonRole.role).where(
        PersonRole.person_id == person_id, PersonRole.revoked_at.is_(None))))


async def test_client_admin_cannot_remove_the_owner(client, db, seeded_user):
    """Removing a contact follows the same rank rule as adding or editing
    one: only somebody below the caller."""
    staff = await _headers(client)
    org = (await client.post("/clients", headers=staff, json={"name": "Acme"})).json()
    owner_id = await _contact(db, "client_owner", client_id=org["id"])
    peer_id = await _contact(db, "client_admin", client_id=org["id"])
    db.add(ContactProfile(person_id=owner_id, client_id=org["id"],
                          org_title="CIO", functions=[]))
    await db.commit()
    admin = await _anchored_login(db, client, "client_admin",
                                  "rm-admin@test.example.com", client_id=org["id"])

    for person_id, role in ((owner_id, "client_owner"), (peer_id, "client_admin")):
        resp = await client.delete(f"/clients/{org['id']}/contacts/{person_id}",
                                   headers=admin)
        assert resp.status_code == 403, resp.text
        assert resp.json()["detail"]["code"] == "rank_too_low"
        assert await _active_roles(db, person_id) == [role]
    contacts = {c["person_id"]: c for c in (await client.get(
        f"/clients/{org['id']}/contacts", headers=staff)).json()}
    assert contacts[str(owner_id)]["org_title"] == "CIO"   # nothing was written


async def test_vendor_admin_cannot_remove_the_owner(client, db, seeded_user):
    staff = await _headers(client)
    org = (await client.post("/partners", headers=staff, json={"name": "Vend"})).json()
    owner_id = await _contact(db, "vendor_owner", partner_id=org["id"])
    admin = await _anchored_login(db, client, "vendor_admin",
                                  "rm-vadmin@test.example.com", partner_id=org["id"])

    resp = await client.delete(f"/partners/{org['id']}/contacts/{owner_id}",
                               headers=admin)
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"]["code"] == "rank_too_low"
    assert await _active_roles(db, owner_id) == ["vendor_owner"]


async def test_staff_cannot_remove_a_contact_of_their_own_rank(client, db, seeded_user):
    """The rule is about rank, not about being staff: a contact who also holds
    a role as high as the caller's is out of reach, as for an edit."""
    staff = await _headers(client)
    org = (await client.post("/clients", headers=staff, json={"name": "Acme"})).json()
    both_id = await _contact(db, "client_viewer", client_id=org["id"])
    db.add(PersonRole(person_id=both_id, role="staff"))
    await db.commit()
    changer = await _staff_without(db, client, "clients", "delete",
                                   "rm-staff@test.example.com")

    resp = await client.delete(f"/clients/{org['id']}/contacts/{both_id}",
                               headers=changer)
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"]["code"] == "rank_too_low"
    assert await _active_roles(db, both_id) == ["client_viewer", "staff"]


async def test_client_admin_can_remove_a_viewer(client, db, seeded_user):
    staff = await _headers(client)
    org = (await client.post("/clients", headers=staff, json={"name": "Acme"})).json()
    viewer_id = await _contact(db, "client_viewer", client_id=org["id"])
    admin = await _anchored_login(db, client, "client_admin",
                                  "rm-admin2@test.example.com", client_id=org["id"])

    resp = await client.delete(f"/clients/{org['id']}/contacts/{viewer_id}",
                               headers=admin)
    assert resp.status_code == 204, resp.text
    assert await _active_roles(db, viewer_id) == []


async def test_client_owner_can_remove_an_admin(client, db, seeded_user):
    staff = await _headers(client)
    org = (await client.post("/clients", headers=staff, json={"name": "Acme"})).json()
    admin_id = await _contact(db, "client_admin", client_id=org["id"])
    owner = await _anchored_login(db, client, "client_owner",
                                  "rm-owner@test.example.com", client_id=org["id"])

    resp = await client.delete(f"/clients/{org['id']}/contacts/{admin_id}",
                               headers=owner)
    assert resp.status_code == 204, resp.text
    assert await _active_roles(db, admin_id) == []


async def test_contact_can_remove_themselves(client, db, seeded_user):
    """Nobody ranks below themselves, so leaving is its own case."""
    staff = await _headers(client)
    cases = (("/clients", "client_admin", "client_id", "leave-c@test.example.com"),
             ("/partners", "vendor_owner", "partner_id", "leave-v@test.example.com"))
    for prefix, role, anchor_col, email in cases:
        org = (await client.post(prefix, headers=staff,
                                 json={"name": f"Left by {role}"})).json()
        me = await _anchored_login(db, client, role, email, **{anchor_col: org["id"]})
        my_id = (await client.get("/auth/me/profile", headers=me)).json()["id"]

        resp = await client.delete(f"{prefix}/{org['id']}/contacts/{my_id}", headers=me)
        assert resp.status_code == 204, resp.text
        assert await _active_roles(db, my_id) == []


async def test_removing_an_unknown_contact_is_404(client, db, seeded_user):
    """Somebody who isn't a contact here is not found, whatever their rank,
    and so is an organization the caller can't see: the rank check never says
    who exists elsewhere."""
    staff = await _headers(client)
    org = (await client.post("/clients", headers=staff, json={"name": "Acme"})).json()
    other = (await client.post("/clients", headers=staff, json={"name": "Bravo"})).json()
    other_owner = await _contact(db, "client_owner", client_id=other["id"])
    staff_id = (await client.get("/auth/me/profile", headers=staff)).json()["id"]
    admin = await _anchored_login(db, client, "client_admin",
                                  "rm-admin3@test.example.com", client_id=org["id"])

    for person_id in (uuid.uuid4(), other_owner, staff_id):
        resp = await client.delete(f"/clients/{org['id']}/contacts/{person_id}",
                                   headers=admin)
        assert resp.status_code == 404, resp.text
        assert resp.json()["detail"]["code"] == "contact_not_found"

    resp = await client.delete(f"/clients/{other['id']}/contacts/{other_owner}",
                               headers=admin)
    assert resp.status_code == 404
    assert resp.json()["detail"]["code"] == "org_not_found"
    assert await _active_roles(db, other_owner) == ["client_owner"]


@pytest.mark.parametrize("field,value", [
    ("tier", "strategic"), ("tier", None),
    ("status", "inactive"), ("status", None),
    # an id that names nobody gets the same answer as a real person's
    ("account_manager_id", "00000000-0000-4000-8000-000000000000"),
    ("account_manager_id", None),
])
async def test_client_login_cannot_change_tier_status_or_manager(
        client, db, seeded_user, field, value):
    staff = await _headers(client)
    org = await _org_with_manager(client, staff, "/clients", "Acme", tier="preferred")
    owner = await _anchored_login(db, client, "client_owner",
                                  "staff-only-c@test.example.com", client_id=org["id"])

    resp = await client.patch(f"/clients/{org['id']}", headers=owner,
                              json={"phone": "555-0100", field: value})
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"] == {"code": "staff_only_field", "field": field}
    # refused as a whole: the phone number beside it isn't saved either
    assert (await client.get(f"/clients/{org['id']}", headers=staff)).json() == {
        **org, "contact_count": 1}


async def test_client_login_cannot_set_a_manager_where_there_is_none(
        client, db, seeded_user):
    staff = await _headers(client)
    org = (await client.post("/clients", headers=staff, json={"name": "Acme"})).json()
    owner = await _anchored_login(db, client, "client_owner",
                                  "staff-only-n@test.example.com", client_id=org["id"])
    my_id = (await client.get("/auth/me/profile", headers=owner)).json()["id"]

    resp = await client.patch(f"/clients/{org['id']}", headers=owner,
                              json={"account_manager_id": my_id})
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"] == {
        "code": "staff_only_field", "field": "account_manager_id"}


async def test_client_login_can_save_the_form_with_those_unchanged(
        client, db, seeded_user):
    """A form that sends every field still saves, with a manager or without
    one, and the audit row names only what changed."""
    staff = await _headers(client)
    with_manager = await _org_with_manager(client, staff, "/clients", "Acme",
                                           tier="preferred", status="prospect")
    without = (await client.post("/clients", headers=staff, json={"name": "Bravo"})).json()
    for n, org in enumerate((with_manager, without)):
        owner = await _anchored_login(db, client, "client_owner",
                                      f"form-c{n}@test.example.com", client_id=org["id"])
        manager_id = org["account_manager"] and org["account_manager"]["id"]
        resp = await client.patch(f"/clients/{org['id']}", headers=owner, json={
            "name": org["name"], "code": None, "status": org["status"],
            "tier": org["tier"], "account_manager_id": manager_id,
            "phone": "555-0100", "website": None, "city": None, "region": None})
        assert resp.status_code == 200, resp.text
        assert resp.json() == {**org, "phone": "555-0100", "contact_count": 1}
        changes = await db.scalar(select(AuditLog.changes).where(
            AuditLog.entity_id == org["id"], AuditLog.action == "update"))
        assert changes == {"phone": {"from": None, "to": "555-0100"}}


@pytest.mark.parametrize("field,value", [
    ("status", "inactive"), ("status", None),
    ("account_manager_id", "00000000-0000-4000-8000-000000000000"),
    ("account_manager_id", None),
])
async def test_vendor_login_cannot_change_status_or_manager(
        client, db, seeded_user, field, value):
    staff = await _headers(client)
    org = await _org_with_manager(client, staff, "/partners", "Vend")
    owner = await _anchored_login(db, client, "vendor_owner",
                                  "staff-only-v@test.example.com", partner_id=org["id"])

    resp = await client.patch(f"/partners/{org['id']}", headers=owner,
                              json={"phone": "555-0100", field: value})
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"] == {"code": "staff_only_field", "field": field}

    # both unchanged: saves
    resp = await client.patch(f"/partners/{org['id']}", headers=owner, json={
        "phone": "555-0100", "status": "active",
        "account_manager_id": org["account_manager"]["id"]})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {**org, "phone": "555-0100", "contact_count": 1}
    # a partner has no tier, so naming one is still that error
    resp = await client.patch(f"/partners/{org['id']}", headers=owner,
                              json={"tier": "standard"})
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "tier_not_allowed"


async def test_changing_a_hidden_organization_is_still_404(client, db, seeded_user):
    staff = await _headers(client)
    org = (await client.post("/clients", headers=staff, json={"name": "Acme"})).json()
    other = (await client.post("/clients", headers=staff, json={"name": "Bravo"})).json()
    owner = await _anchored_login(db, client, "client_owner",
                                  "hidden-c@test.example.com", client_id=org["id"])
    for org_id in (other["id"], uuid.uuid4()):
        resp = await client.patch(f"/clients/{org_id}", headers=owner,
                                  json={"tier": "strategic"})
        assert resp.status_code == 404
        assert resp.json()["detail"] == {"code": "org_not_found"}


async def test_client_login_cannot_choose_them_on_a_new_client(client, db, seeded_user):
    """No client role may add clients, but an override can allow it. A new
    client then starts with the defaults, which only staff can change."""
    staff = await _headers(client)
    org = (await client.post("/clients", headers=staff, json={"name": "Acme"})).json()
    owner = await _anchored_login(db, client, "client_owner",
                                  "adder-c@test.example.com", client_id=org["id"])
    my_id = (await client.get("/auth/me/profile", headers=owner)).json()["id"]
    db.add(PermissionOverride(person_id=my_id, resource="clients",
                              action="add", allow=True))
    await db.commit()

    for field, value in (("tier", "strategic"), ("status", "prospect"),
                         ("account_manager_id", my_id)):
        resp = await client.post("/clients", headers=owner,
                                 json={"name": "Second", field: value})
        assert resp.status_code == 403, resp.text
        assert resp.json()["detail"] == {"code": "staff_only_field", "field": field}
    assert [o["name"] for o in (await client.get("/clients", headers=staff)).json()] == [
        "Acme"]

    resp = await client.post("/clients", headers=owner, json={
        "name": "Second", "tier": "standard", "status": "active",
        "account_manager_id": None})
    assert resp.status_code == 201, resp.text
    assert (resp.json()["tier"], resp.json()["status"]) == ("standard", "active")


async def test_staff_still_can(client, db, seeded_user):
    """Staff change all three, and remove an owner."""
    staff = await _headers(client)
    me = (await client.get("/auth/me/profile", headers=staff)).json()
    for prefix, role, anchor_col, extra in (
            ("/clients", "client_owner", "client_id", {"tier": "strategic"}),
            ("/partners", "vendor_owner", "partner_id", {})):
        org = (await client.post(prefix, headers=staff, json={"name": "Org"})).json()
        resp = await client.patch(f"{prefix}/{org['id']}", headers=staff, json={
            "status": "inactive", "account_manager_id": me["id"], **extra})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "inactive"
        assert body["account_manager"]["id"] == me["id"]
        assert body["tier"] == extra.get("tier")
        cleared = await client.patch(f"{prefix}/{org['id']}", headers=staff,
                                     json={"account_manager_id": None})
        assert cleared.json()["account_manager"] is None

        owner_id = await _contact(db, role, **{anchor_col: org["id"]})
        assert (await client.delete(f"{prefix}/{org['id']}/contacts/{owner_id}",
                                    headers=staff)).status_code == 204
        assert await _active_roles(db, owner_id) == []


# ── each role counts only at its own organization (SS-675) ──────────

# (route prefix, role name prefix, the PersonRole column that names the org)
ORG_KINDS = [("/clients", "client", "client_id"), ("/partners", "vendor", "partner_id")]
org_kinds = pytest.mark.parametrize("prefix,kind,col", ORG_KINDS)


async def _login_at(db, client, email, *grants):
    """A login holding `grants` [(role, {"client_id": ...})], and its id."""
    person = Person(first_name="Two", last_name="Orgs")
    db.add(person)
    await db.flush()
    for role, anchor in grants:
        db.add(PersonRole(person_id=person.id, role=role, **anchor))
    await db.commit()
    return await make_login(db, client, person, email), person.id


async def _two_orgs(client, staff, prefix):
    out = []
    for name in ("Acme", "Bravo"):
        resp = await client.post(prefix, headers=staff, json={"name": name})
        assert resp.status_code == 201, resp.text
        out.append(resp.json()["id"])
    return out


async def _grant_action(db, role, resource, action):
    await db.execute(text("INSERT INTO role_permissions (role, resource, action) "
                          "VALUES (:r, :res, :a) ON CONFLICT DO NOTHING"),
                     {"r": role, "res": resource, "a": action})
    await db.commit()


def _refused(resp, status=403, code="forbidden"):
    assert resp.status_code == status, resp.text
    assert resp.json()["detail"]["code"] == code


@org_kinds
async def test_owner_at_one_org_cannot_edit_the_one_they_only_view(
        client, db, seeded_user, prefix, kind, col):
    staff = await _headers(client)
    a, b = await _two_orgs(client, staff, prefix)
    both, _ = await _login_at(db, client, "both@test.example.com",
                              (f"{kind}_owner", {col: a}), (f"{kind}_viewer", {col: b}))

    _refused(await client.patch(f"{prefix}/{b}", headers=both, json={"phone": "555-0100"}))
    assert (await client.get(f"{prefix}/{b}", headers=both)).json()["phone"] is None
    assert await db.scalar(select(AuditLog.id).where(
        AuditLog.entity_id == b, AuditLog.action == "update")) is None

    resp = await client.patch(f"{prefix}/{a}", headers=both, json={"phone": "555-0100"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["phone"] == "555-0100"


@org_kinds
async def test_owner_at_one_org_cannot_touch_the_contacts_of_the_other(
        client, db, seeded_user, prefix, kind, col):
    staff = await _headers(client)
    a, b = await _two_orgs(client, staff, prefix)
    both, my_id = await _login_at(db, client, "both@test.example.com",
                                  (f"{kind}_owner", {col: a}), (f"{kind}_viewer", {col: b}))
    viewer = await _contact(db, f"{kind}_viewer", **{col: b})
    newcomer = await _mk_person(db)

    contacts = f"{prefix}/{b}/contacts"
    before = (await client.get(contacts, headers=both)).json()
    assert {c["person_id"] for c in before} == {str(my_id), str(viewer)}
    _refused(await client.post(contacts, headers=both,
                               json={"person_id": str(newcomer.id)}))
    for body in ({"tier": "admin"}, {"org_title": "CIO"}):
        _refused(await client.patch(f"{contacts}/{viewer}", headers=both, json=body))
    # their own row there too: a viewer can't promote themself with a role from A
    _refused(await client.patch(f"{contacts}/{my_id}", headers=both, json={"tier": "owner"}))
    _refused(await client.delete(f"{contacts}/{viewer}", headers=both))
    assert (await client.get(contacts, headers=both)).json() == before
    # at their own organization all three still work
    ours = f"{prefix}/{a}/contacts"
    assert (await client.post(ours, headers=both, json={
        "person_id": str(newcomer.id)})).status_code == 201
    assert (await client.patch(f"{ours}/{newcomer.id}", headers=both,
                               json={"tier": "admin"})).status_code == 200
    assert (await client.delete(f"{ours}/{newcomer.id}", headers=both)).status_code == 204


@org_kinds
async def test_archiving_needs_delete_at_that_org(client, db, seeded_user, prefix, kind, col):
    staff = await _headers(client)
    a, b = await _two_orgs(client, staff, prefix)
    await _grant_action(db, f"{kind}_owner", prefix.strip("/"), "delete")
    both, _ = await _login_at(db, client, "both@test.example.com",
                              (f"{kind}_owner", {col: a}), (f"{kind}_viewer", {col: b}))
    for action in ("archive", "unarchive"):
        _refused(await client.post(f"{prefix}/{b}/{action}", headers=both))
        assert (await client.post(f"{prefix}/{a}/{action}",
                                  headers=both)).status_code == 204


@org_kinds
async def test_an_org_the_role_there_cannot_view_is_404(
        client, db, seeded_user, prefix, kind, col):
    """`view` taken from the viewer role: the organization where the person is
    a viewer reads as missing, although they are an owner elsewhere."""
    staff = await _headers(client)
    a, b = await _two_orgs(client, staff, prefix)
    both, my_id = await _login_at(db, client, "both@test.example.com",
                                  (f"{kind}_owner", {col: a}), (f"{kind}_viewer", {col: b}))
    await db.execute(text("DELETE FROM role_permissions WHERE role = :r AND resource = :res"),
                     {"r": f"{kind}_viewer", "res": prefix.strip("/")})
    await db.commit()

    assert [o["id"] for o in (await client.get(prefix, headers=both)).json()] == [a]
    _refused(await client.get(f"{prefix}/{b}", headers=both), 404, "org_not_found")
    _refused(await client.get(f"{prefix}/{b}/contacts", headers=both), 404, "org_not_found")
    _refused(await client.patch(f"{prefix}/{b}", headers=both, json={"phone": "1"}),
             404, "org_not_found")
    _refused(await client.delete(f"{prefix}/{b}/contacts/{my_id}", headers=both),
             404, "org_not_found")


@org_kinds
async def test_owner_removes_their_admin_who_owns_another_org(
        client, db, seeded_user, prefix, kind, col):
    """A rank held at another organization protects nobody here."""
    staff = await _headers(client)
    a, b = await _two_orgs(client, staff, prefix)
    owner, _ = await _login_at(db, client, "own-a@test.example.com",
                               (f"{kind}_owner", {col: a}))
    admin = await _contact(db, f"{kind}_admin", **{col: a})
    db.add(PersonRole(person_id=admin, role=f"{kind}_owner", **{col: b}))
    await db.commit()

    contact = f"{prefix}/{a}/contacts/{admin}"
    resp = await client.patch(contact, headers=owner, json={"tier": "viewer"})
    assert resp.status_code == 200, resp.text
    resp = await client.delete(contact, headers=owner)
    assert resp.status_code == 204, resp.text
    assert await _active_roles(db, admin) == [f"{kind}_owner"]      # the one at B
    # and may add them back
    resp = await client.post(f"{prefix}/{a}/contacts", headers=owner,
                             json={"person_id": str(admin), "tier": "admin"})
    assert resp.status_code == 201, resp.text


@org_kinds
async def test_a_rank_from_another_org_gives_no_power_here(
        client, db, seeded_user, prefix, kind, col):
    """An admin here who is an owner elsewhere is an admin here: no touching
    the owner or a fellow admin, no making owners or admins."""
    staff = await _headers(client)
    a, b = await _two_orgs(client, staff, prefix)
    admin, _ = await _login_at(db, client, "adm-a@test.example.com",
                               (f"{kind}_admin", {col: a}), (f"{kind}_owner", {col: b}))
    owner_id = await _contact(db, f"{kind}_owner", **{col: a})
    peer_id = await _contact(db, f"{kind}_admin", **{col: a})
    viewer_id = await _contact(db, f"{kind}_viewer", **{col: a})
    newcomer = await _mk_person(db)

    contacts = f"{prefix}/{a}/contacts"
    for person_id in (owner_id, peer_id):
        _refused(await client.delete(f"{contacts}/{person_id}", headers=admin),
                 code="rank_too_low")
        _refused(await client.patch(f"{contacts}/{person_id}", headers=admin,
                                    json={"org_title": "x"}), code="rank_too_low")
    for tier in ("owner", "admin"):
        _refused(await client.post(contacts, headers=admin, json={
            "person_id": str(newcomer.id), "tier": tier}), code="rank_too_low")
        _refused(await client.patch(f"{contacts}/{viewer_id}", headers=admin,
                                    json={"tier": tier}), code="rank_too_low")
    assert (await client.delete(f"{contacts}/{viewer_id}", headers=admin)).status_code == 204


async def test_a_staff_member_who_is_a_contact_stays_out_of_reach(client, db, seeded_user):
    """A role tied to no organization counts everywhere, so an owner can't
    edit or remove a staff member listed as their viewer."""
    staff = await _headers(client)
    a, _b = await _two_orgs(client, staff, "/clients")
    owner, _ = await _login_at(db, client, "own-a@test.example.com",
                               ("client_owner", {"client_id": a}))
    member = await _contact(db, "client_viewer", client_id=a)
    db.add(PersonRole(person_id=member, role="staff"))
    await db.commit()
    contact = f"/clients/{a}/contacts/{member}"
    _refused(await client.delete(contact, headers=owner), code="rank_too_low")
    _refused(await client.patch(contact, headers=owner, json={"tier": "admin"}),
             code="rank_too_low")
    assert await _active_roles(db, member) == ["client_viewer", "staff"]


async def test_a_partner_role_gives_no_power_over_a_client(client, db, seeded_user):
    staff = await _headers(client)
    a, _b = await _two_orgs(client, staff, "/clients")
    p, _q = await _two_orgs(client, staff, "/partners")
    both, person_id = await _login_at(db, client, "both@test.example.com",
                                      ("vendor_owner", {"partner_id": p}),
                                      ("client_viewer", {"client_id": a}))
    # neither role grants clients:change, so the guard itself refuses
    _refused(await client.patch(f"/clients/{a}", headers=both, json={"phone": "1"}))
    # an override lets them edit the client, still as the viewer they are there
    admin_id = await _contact(db, "client_admin", client_id=a)
    db.add(PermissionOverride(person_id=person_id, resource="clients", action="change",
                              allow=True))
    await db.commit()
    assert (await client.patch(f"/clients/{a}", headers=both,
                               json={"phone": "1"})).status_code == 200
    _refused(await client.delete(f"/clients/{a}/contacts/{admin_id}", headers=both),
             code="rank_too_low")


@pytest.mark.parametrize("allow", [True, False])
async def test_an_override_on_change_applies_at_each_client(client, db, seeded_user, allow):
    staff = await _headers(client)
    a, b = await _two_orgs(client, staff, "/clients")
    both, person_id = await _login_at(
        db, client, "both@test.example.com",
        ("client_owner", {"client_id": a}), ("client_viewer", {"client_id": b}))
    db.add(PermissionOverride(person_id=person_id, resource="clients", action="change",
                              allow=allow))
    await db.commit()
    for org_id in (a, b):
        resp = await client.patch(f"/clients/{org_id}", headers=both, json={"phone": "1"})
        assert resp.status_code == (200 if allow else 403), resp.text
        assert (await client.get(f"/clients/{org_id}", headers=both)
                ).json()["can_change"] is allow


@org_kinds
async def test_can_change_says_what_the_role_at_that_org_allows(
        client, db, seeded_user, prefix, kind, col):
    staff = await _headers(client)
    a, b = await _two_orgs(client, staff, prefix)
    both, _ = await _login_at(db, client, "both@test.example.com",
                              (f"{kind}_owner", {col: a}), (f"{kind}_viewer", {col: b}))
    looker = await _staff_without(db, client, prefix.strip("/"), "change",
                                  "looker@test.example.com")
    for headers, want in ((staff, {a: True, b: True}), (both, {a: True, b: False}),
                          (looker, {a: False, b: False})):
        rows = (await client.get(prefix, headers=headers)).json()
        assert {r["id"]: r["can_change"] for r in rows} == want
        for org_id, can_change in want.items():
            row = (await client.get(f"{prefix}/{org_id}", headers=headers)).json()
            assert row["can_change"] is can_change
    # the row a save answers with says it too
    resp = await client.patch(f"{prefix}/{a}", headers=both, json={"phone": "1"})
    assert resp.json()["can_change"] is True


async def test_can_change_on_a_partners_children(client, db, seeded_user):
    staff = await _headers(client)
    a, b = await _two_orgs(client, staff, "/partners")
    assert (await client.patch(f"/partners/{b}", headers=staff,
                               json={"parent_id": a})).json()["can_change"] is True
    both, _ = await _login_at(db, client, "both@test.example.com",
                              ("vendor_owner", {"partner_id": a}),
                              ("vendor_viewer", {"partner_id": b}))
    [child] = (await client.get(f"/partners/{a}/children", headers=both)).json()
    assert child["id"] == b and child["can_change"] is False
