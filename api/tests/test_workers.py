"""Workers: profiles, blacklist↔login coupling, certifications, levels."""

import uuid

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.config import get_settings
from serversherpa.db.models import (
    Partner,
    PermissionOverride,
    Person,
    PersonRole,
    UserAccount,
    WorkerCertification,
    WorkerProfile,
)
from serversherpa.security.passwords import hash_password
from tests.test_sites_api import make_login

PW = "CorrectHorse9!"


async def _headers(client, email="alice@test.example.com"):
    resp = await client.post("/auth/login", json={"email": email, "password": PW})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _mk_worker(db, *, first="Wan", last="Worker",
                     email="wan@test.example.com", account=True):
    person = Person(first_name=first, last_name=last, email=email)
    db.add(person)
    await db.flush()
    if account:
        db.add(UserAccount(
            person_id=person.id, email=email,
            password_hash=hash_password(
                PW, pepper=get_settings().password_pepper.get_secret_value())))
    db.add(PersonRole(person_id=person.id, role="worker"))
    await db.commit()
    return person


async def test_list_workers_with_profile_defaults(client, seeded_user, db):
    await _mk_worker(db)
    headers = await _headers(client)
    body = (await client.get("/workers", headers=headers)).json()
    assert len(body) == 1
    w = body[0]
    assert w["display_name"] == "Wan Worker"
    assert w["status"] == "active"        # no profile row yet → defaults
    assert w["trade"] is None
    assert w["partner"] is None
    assert w["has_account"] is True


async def test_profile_upsert_with_level_and_partner(client, seeded_user, db):
    worker = await _mk_worker(db)
    headers = await _headers(client)
    partner = (await client.post("/partners", headers=headers, json={
        "name": "Northwind Staffing", "partner_types": ["staffing"]})).json()

    resp = await client.put(f"/workers/{worker.id}/profile", headers=headers, json={
        "trade": "Server tech", "level": "L4", "partner_id": partner["id"],
        "status": "standby"})
    assert resp.status_code == 204

    w = (await client.get("/workers", headers=headers)).json()[0]
    assert w["trade"] == "Server tech"
    assert w["level"] == "L4"
    assert w["status"] == "standby"
    assert w["partner"]["name"] == "Northwind Staffing"

    # bad level / partner rejected
    assert (await client.put(f"/workers/{worker.id}/profile", headers=headers,
                             json={"level": "L9"})).status_code == 422
    resp = await client.put(f"/workers/{worker.id}/profile", headers=headers,
                            json={"partner_id": str(worker.id)})
    assert resp.json()["detail"]["code"] == "partner_not_found"


async def test_profile_upsert_conflict_recovers_via_savepoint(
        client, seeded_user, db, monkeypatch):
    """worker_profiles' PK is person_id. Simulate the real race: a profile
    already exists (committed), but force the handler's own initial
    `db.get(WorkerProfile, ...)` to miss it exactly once, so the request
    takes the create path and collides for real on flush. The savepoint
    must recover — expunge the failed insert, re-select the concurrent
    winner, apply the PUT's field values to it, and audit an honest diff
    off the pre-existing values (not blank defaults)."""
    worker = await _mk_worker(db)
    db.add(WorkerProfile(person_id=worker.id, trade="Old trade",
                         status="active", created_by=seeded_user.id))
    await db.commit()

    orig_get = AsyncSession.get
    state = {"tripped": False}

    async def fake_get(self, entity, ident, *args, **kwargs):
        if entity is WorkerProfile and not state["tripped"]:
            state["tripped"] = True
            return None
        return await orig_get(self, entity, ident, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "get", fake_get)

    headers = await _headers(client)
    resp = await client.put(f"/workers/{worker.id}/profile", headers=headers, json={
        "trade": "New trade", "status": "standby"})
    assert resp.status_code == 204
    assert state["tripped"]      # the seam actually fired

    w = (await client.get("/workers", headers=headers)).json()[0]
    assert w["trade"] == "New trade"
    assert w["status"] == "standby"

    db.add(PersonRole(person_id=seeded_user.id, role="admin"))
    await db.commit()
    audit_rows = [r for r in (await client.get(
        f"/audit?entity_type=worker&entity_id={worker.id}",
        headers=headers)).json() if r["action"] == "profile.update"]
    assert len(audit_rows) == 1
    assert audit_rows[0]["changes"]["trade"] == {"from": "Old trade", "to": "New trade"}
    assert audit_rows[0]["changes"]["status"] == {"from": "active", "to": "standby"}


async def test_blacklist_requires_note_and_kills_login(client, seeded_user, db):
    worker = await _mk_worker(db)
    headers = await _headers(client)
    worker_session = await _headers(client, email="wan@test.example.com")

    # no note → rejected
    resp = await client.put(f"/workers/{worker.id}/profile", headers=headers,
                            json={"status": "blacklist"})
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "blacklist_requires_note"

    # with note → blacklisted, account disabled, sessions dead
    resp = await client.put(f"/workers/{worker.id}/profile", headers=headers, json={
        "status": "blacklist", "status_note": "No-show on two moves"})
    assert resp.status_code == 204
    assert (await client.get("/auth/me", headers=worker_session)).status_code == 401
    login = await client.post("/auth/login", json={
        "email": "wan@test.example.com", "password": PW})
    assert login.status_code == 401
    assert login.json()["detail"]["code"] == "account_disabled"

    # leaving blacklist re-enables login
    resp = await client.put(f"/workers/{worker.id}/profile", headers=headers,
                            json={"status": "active"})
    assert resp.status_code == 204
    assert (await client.post("/auth/login", json={
        "email": "wan@test.example.com", "password": PW})).status_code == 200


async def test_blacklist_elevated_target_requires_rank(client, seeded_user, db):
    """Blacklisting someone who also holds an elevated role requires
    outranking them (rank rule), not just holding a particular role."""
    from sqlalchemy import text

    worker = await _mk_worker(db, first="Ed", last="Elevated",
                              email="ed@test.example.com")
    db.add(PersonRole(person_id=worker.id, role="admin"))
    await db.commit()

    # plain staff (rank 40) is outranked by the target's admin grant (rank 60)
    headers = await _headers(client)
    resp = await client.put(f"/workers/{worker.id}/profile", headers=headers, json={
        "status": "blacklist", "status_note": "Investigation pending"})
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "rank_too_low"

    # a super_admin (rank 80) outranks the target and may proceed
    await db.execute(text(
        "UPDATE person_roles SET role='super_admin' WHERE person_id=:p"),
        {"p": seeded_user.id})
    await db.commit()
    super_headers = await _headers(client)
    resp = await client.put(f"/workers/{worker.id}/profile", headers=super_headers, json={
        "status": "blacklist", "status_note": "Investigation pending"})
    assert resp.status_code == 204


async def test_certifications_crud(client, seeded_user, db):
    worker = await _mk_worker(db)
    headers = await _headers(client)

    resp = await client.post(f"/workers/{worker.id}/certifications", headers=headers,
                             json={"name": "OSHA 30", "issuer": "OSHA",
                                   "issued_on": "2024-05-01", "expires_on": "2026-05-01"})
    assert resp.status_code == 201
    cert = resp.json()
    await client.post(f"/workers/{worker.id}/certifications", headers=headers,
                      json={"name": "Background check", "expires_on": "2030-01-01"})

    listing = (await client.get(f"/workers/{worker.id}/certifications",
                                headers=headers)).json()
    assert [c["name"] for c in listing] == ["OSHA 30", "Background check"]

    # expired count surfaces in the workers list (2026-05-01 < today)
    w = (await client.get("/workers", headers=headers)).json()[0]
    assert w["cert_count"] == 2
    assert w["certs_expired"] == 1

    assert (await client.delete(
        f"/workers/{worker.id}/certifications/{cert['id']}",
        headers=headers)).status_code == 204
    listing = (await client.get(f"/workers/{worker.id}/certifications",
                                headers=headers)).json()
    assert len(listing) == 1


async def test_certifications_expose_source_and_learning_initiative(client, seeded_user, db):
    """Manual certs read back as source "manual"; a cert written by a learning
    sign-off carries source "learning" and the initiative it came from."""
    from serversherpa.db.models import WorkerCertification

    worker = await _mk_worker(db)
    headers = await _headers(client)
    created = (await client.post(f"/workers/{worker.id}/certifications", headers=headers,
                                 json={"name": "OSHA 30"})).json()
    assert created["source"] == "manual"
    assert created["learning_initiative_id"] is None

    initiative_id = uuid.uuid4()
    db.add(WorkerCertification(person_id=worker.id, name="Forklift safety",
                               source="learning", learning_initiative_id=initiative_id))
    await db.commit()

    listing = (await client.get(f"/workers/{worker.id}/certifications",
                                headers=headers)).json()
    by_name = {c["name"]: c for c in listing}
    assert by_name["OSHA 30"]["source"] == "manual"
    assert by_name["OSHA 30"]["learning_initiative_id"] is None
    assert by_name["Forklift safety"]["source"] == "learning"
    assert by_name["Forklift safety"]["learning_initiative_id"] == str(initiative_id)


async def test_levels_seeded_and_staff_readonly(client, seeded_user, db):
    """Editing the level scale is vocabulary and is gated on `devtools`
    (developer-only) — see test_lookup_gates.py for the admin-forbidden /
    developer-allowed matrix. Staff (and admin) stay read-only here."""
    # staff can read
    headers = await _headers(client)
    levels = (await client.get("/worker-levels", headers=headers)).json()
    assert [l["level"] for l in levels] == ["L1", "L2", "L3", "L4", "L5", "L6"]
    assert levels[0]["title"] == "Apprentice"

    # staff cannot edit
    resp = await client.patch("/worker-levels/L1", headers=headers,
                              json={"title": "Trainee"})
    assert resp.status_code == 403


async def _dev_headers(client, db, email="lvldev@test.example.com"):
    person = Person(first_name="Dev", last_name="Ops", email=email)
    db.add(person)
    await db.flush()
    db.add(UserAccount(
        person_id=person.id, email=email,
        password_hash=hash_password(
            PW, pepper=get_settings().password_pepper.get_secret_value())))
    db.add(PersonRole(person_id=person.id, role="developer"))
    await db.commit()
    return await _headers(client, email=email)


async def test_level_explicit_null_on_non_nullable_field_is_422(
        client, seeded_user, db):
    """title/description/expected_skills are all NOT NULL on WorkerLevel
    (db/models.py:236-239). Mirrors update_status_value's pre-check —
    update_level used to silently drop these via an `if value is not None`
    in-loop guard instead of rejecting them."""
    headers = await _dev_headers(client, db)
    for field in ("title", "description", "expected_skills"):
        resp = await client.patch("/worker-levels/L1", headers=headers,
                                  json={field: None})
        assert resp.status_code == 422, f"{field}: {resp.status_code}"
        assert resp.json()["detail"]["code"] == f"{field}_required"


async def test_level_empty_expected_skills_is_accepted_and_persists(
        client, seeded_user, db):
    """The regression guard: expected_skills=[] is a legitimate "no listed
    skills" value, not an absent one. The old `if value is not None` guard
    would have silently dropped it (falsy, but not None — so it actually
    passed that guard!) — this pins that it round-trips for real."""
    headers = await _dev_headers(client, db)
    resp = await client.patch("/worker-levels/L2", headers=headers,
                              json={"expected_skills": []})
    assert resp.status_code == 200
    assert resp.json()["expected_skills"] == []

    levels = (await client.get("/worker-levels", headers=headers)).json()
    l2 = [l for l in levels if l["level"] == "L2"][0]
    assert l2["expected_skills"] == []


async def test_level_empty_patch_writes_no_audit_and_does_not_bump_updated_at(
        client, seeded_user, db):
    from sqlalchemy import select

    from serversherpa.db.models import AuditLog, WorkerLevel

    headers = await _dev_headers(client, db)
    before = await db.get(WorkerLevel, "L3")
    before_updated_at = before.updated_at

    resp = await client.patch("/worker-levels/L3", headers=headers, json={})
    assert resp.status_code == 200

    await db.refresh(before)
    assert before.updated_at == before_updated_at
    audit_row = await db.scalar(select(AuditLog).where(
        AuditLog.entity_type == "worker_level", AuditLog.entity_id == "L3"))
    assert audit_row is None


async def test_all_seeded_worker_statuses_are_assignable(client, seeded_user, db):
    """The three worker rows seeded by 0012_status_values (active, standby,
    blacklist) must all remain assignable now that WorkerProfileIn.status is
    runtime-validated against status_values instead of a frozen Literal."""
    worker = await _mk_worker(db)
    headers = await _headers(client)

    resp = await client.put(f"/workers/{worker.id}/profile", headers=headers,
                            json={"status": "standby"})
    assert resp.status_code == 204

    resp = await client.put(f"/workers/{worker.id}/profile", headers=headers,
                            json={"status": "blacklist", "status_note": "reason"})
    assert resp.status_code == 204

    resp = await client.put(f"/workers/{worker.id}/profile", headers=headers,
                            json={"status": "active"})
    assert resp.status_code == 204


async def test_list_workers_carries_status_label_and_color(client, seeded_user, db):
    """The portal renders the chip straight from these, mirroring sites.py:76 —
    so an unlabelled worker row means a blank chip, not a fallback."""
    worker = await _mk_worker(db)
    headers = await _headers(client)

    w = (await client.get("/workers", headers=headers)).json()[0]
    assert (w["status"], w["status_label"], w["status_color"]) == (
        "active", "Active", "#178a4c")          # profile-less → defaults

    await client.put(f"/workers/{worker.id}/profile", headers=headers,
                     json={"status": "standby"})
    w = (await client.get("/workers", headers=headers)).json()[0]
    assert (w["status_label"], w["status_color"]) == ("Standby", "#a36207")


async def test_worker_on_deactivated_status_keeps_its_real_label(
        client, seeded_user, db):
    """status_labels() must NOT filter is_active. Retirement is is_active (there
    is no DELETE), and worker_profiles.status has a composite FK into
    status_values — so a worker CAN sit on a deactivated status, and it must
    still render as itself rather than degrading to the raw key."""
    worker = await _mk_worker(db)
    headers = await _headers(client)
    await client.put(f"/workers/{worker.id}/profile", headers=headers,
                     json={"status": "standby"})

    await db.execute(text(
        "UPDATE status_values SET is_active = false "
        "WHERE record_type = 'worker' AND key = 'standby'"))
    await db.commit()

    w = (await client.get("/workers", headers=headers)).json()[0]
    assert (w["status_label"], w["status_color"]) == ("Standby", "#a36207")


async def test_non_worker_rejected(client, seeded_user):
    headers = await _headers(client)
    me = (await client.get("/auth/me/profile", headers=headers)).json()
    resp = await client.put(f"/workers/{me['id']}/profile", headers=headers,
                            json={"trade": "X"})
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "not_a_worker"


async def test_vendor_contact_sees_only_supplied_workers(client, db, seeded_user):
    from serversherpa.config import get_settings
    from serversherpa.db.models import (Partner, Person, PersonRole,
                                        UserAccount, WorkerProfile)
    from serversherpa.security.passwords import hash_password
    from datetime import UTC, datetime

    pa, pb = Partner(name="VendA"), Partner(name="VendB")
    db.add_all([pa, pb])
    await db.flush()
    w1 = Person(first_name="Wa", last_name="One")
    w2 = Person(first_name="Wb", last_name="Two")
    contact = Person(first_name="V", last_name="Contact",
                     email="v@venda.example.com")
    db.add_all([w1, w2, contact])
    await db.flush()
    db.add_all([WorkerProfile(person_id=w1.id, partner_id=pa.id),
                WorkerProfile(person_id=w2.id, partner_id=pb.id)])
    db.add_all([PersonRole(person_id=w1.id, role="worker"),
                PersonRole(person_id=w2.id, role="worker")])
    db.add(UserAccount(person_id=contact.id, email="v@venda.example.com",
                       password_hash=hash_password(
                           "CorrectHorse9!",
                           pepper=get_settings().password_pepper.get_secret_value()),
                       password_updated_at=datetime.now(UTC)))
    db.add(PersonRole(person_id=contact.id, role="vendor_admin", partner_id=pa.id))
    await db.commit()

    resp = await client.post("/auth/login", json={
        "email": "v@venda.example.com", "password": "CorrectHorse9!"})
    hdrs = {"Authorization": f"Bearer {resp.json()['access_token']}"}
    listing = (await client.get("/workers", headers=hdrs)).json()
    ids = {w["person_id"] for w in listing}
    assert ids == {str(w1.id)}
    resp = await client.put(f"/workers/{w1.id}/profile", headers=hdrs,
                            json={"trade": "racking", "level": "L2",
                                  "status": "active", "partner_id": str(pa.id)})
    assert resp.status_code == 403      # vendor has workers:view only


async def test_unblacklist_elevated_target_requires_rank(client, seeded_user, db):
    """Security-fixes task 5 finding (b): the rank/self checks that guard
    entering blacklist lived only inside `if new_status == "blacklist"`, so
    leaving blacklist (re-enabling the account) ran no check at all. A plain
    staff actor (rank 40) must not be able to un-blacklist a worker who also
    holds an elevated role (admin, rank 60) — mirrors
    test_blacklist_elevated_target_requires_rank but for the reverse
    direction."""
    worker = await _mk_worker(db, first="Ed", last="Elevated",
                              email="ed2@test.example.com")
    db.add(PersonRole(person_id=worker.id, role="admin"))
    db.add(WorkerProfile(person_id=worker.id, status="blacklist",
                         status_note="prior investigation"))
    await db.commit()

    headers = await _headers(client)
    resp = await client.put(f"/workers/{worker.id}/profile", headers=headers,
                            json={"status": "active"})
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "rank_too_low"

    # a super_admin (rank 80) outranks the target and may un-blacklist
    await db.execute(text(
        "UPDATE person_roles SET role='super_admin' WHERE person_id=:p"),
        {"p": seeded_user.id})
    await db.commit()
    super_headers = await _headers(client)
    resp = await client.put(f"/workers/{worker.id}/profile", headers=super_headers,
                            json={"status": "active"})
    assert resp.status_code == 204


async def test_profile_travel_fields_round_trip_and_audit(client, seeded_user, db):
    worker = await _mk_worker(db)
    headers = await _headers(client)

    w = (await client.get("/workers", headers=headers)).json()[0]
    assert (w["will_travel"], w["travel_region"], w["travel_restrictions"]) == (None, None, None)

    resp = await client.put(f"/workers/{worker.id}/profile", headers=headers, json={
        "will_travel": True, "travel_region": "Southeast US",
        "travel_restrictions": "No overnight flights"})
    assert resp.status_code == 204

    w = (await client.get("/workers", headers=headers)).json()[0]
    assert w["will_travel"] is True
    assert w["travel_region"] == "Southeast US"
    assert w["travel_restrictions"] == "No overnight flights"
    d = (await client.get(f"/workers/{worker.id}", headers=headers)).json()
    assert (d["will_travel"], d["travel_region"], d["travel_restrictions"]) == (
        True, "Southeast US", "No overnight flights")

    audit = (await db.execute(text(
        "SELECT changes FROM audit_log WHERE entity_id = :id AND action = 'profile.update'"
        " ORDER BY at DESC LIMIT 1"), {"id": str(worker.id)})).scalar_one()
    assert audit["will_travel"] == {"from": None, "to": True}
    assert audit["travel_region"] == {"from": None, "to": "Southeast US"}

    # No is a real answer, distinct from not set; region and restrictions clear to null
    resp = await client.put(f"/workers/{worker.id}/profile", headers=headers, json={
        "will_travel": False, "travel_region": None, "travel_restrictions": None})
    assert resp.status_code == 204
    w = (await client.get("/workers", headers=headers)).json()[0]
    assert (w["will_travel"], w["travel_region"], w["travel_restrictions"]) == (False, None, None)


# ── each role counts only at its own partner (SS-675) ───────────────


async def _partners(db, *names):
    partners = [Partner(name=n) for n in names]
    db.add_all(partners)
    await db.commit()
    return partners


async def _supplied(db, partner, first, email=None):
    """A worker `partner` supplies; `email` gives them an account too."""
    person = await _mk_worker(db, first=first, email=email, account=email is not None)
    db.add(WorkerProfile(person_id=person.id, partner_id=partner.id))
    await db.commit()
    return person


async def _vendor_login(db, client, email, *grants, worker_of=None, overrides=()):
    """A login holding `grants` [(role, partner)]; `worker_of` makes the
    person that partner's worker too. `overrides` are `workers` actions."""
    person = Person(first_name="Ven", last_name="Dor")
    db.add(person)
    await db.flush()
    for role, partner in grants:
        db.add(PersonRole(person_id=person.id, role=role, partner_id=partner.id))
    if worker_of is not None:
        db.add(PersonRole(person_id=person.id, role="worker"))
        db.add(WorkerProfile(person_id=person.id, partner_id=worker_of.id))
    for action in overrides:
        db.add(PermissionOverride(person_id=person.id, resource="workers",
                                  action=action, allow=True))
    await db.commit()
    return await make_login(db, client, person, email), person


async def _grant_workers(db, role, *actions):
    for action in actions:
        await db.execute(text(
            "INSERT INTO role_permissions (role, resource, action) "
            "VALUES (:r, 'workers', :a) ON CONFLICT DO NOTHING"), {"r": role, "a": action})
    await db.commit()


async def test_writing_to_a_worker_needs_the_action_at_their_partner(
        client, db, seeded_user):
    """Allowed to change, add and delete at one partner and only to look at
    another: the other's workers read, and every write to them is 403. A
    third partner's don't exist."""
    pa, pb, pc = await _partners(db, "VendA", "VendB", "VendC")
    await _grant_workers(db, "vendor_admin", "change", "add", "delete")
    await _grant_workers(db, "vendor_viewer", "view")
    mine, theirs, hidden = [await _supplied(db, p, n) for p, n in (
        (pa, "Mine"), (pb, "Theirs"), (pc, "Hidden"))]
    hdrs, _ = await _vendor_login(db, client, "both@test.example.com",
                                  ("vendor_admin", pa), ("vendor_viewer", pb))
    listed = {w["person_id"] for w in (await client.get("/workers", headers=hdrs)).json()}
    assert listed == {str(mine.id), str(theirs.id)}

    for worker, status, code in ((theirs, 403, "forbidden"),
                                 (hidden, 404, "person_not_found"), (mine, None, None)):
        cert = WorkerCertification(person_id=worker.id, name="OSHA 10")
        db.add(cert)
        await db.commit()
        base = f"/workers/{worker.id}"
        writes = [
            await client.patch(f"{base}/person", headers=hdrs, json={"job_title": "Lead"}),
            await client.put(f"{base}/profile", headers=hdrs, json={"trade": "racking"}),
            await client.post(f"{base}/certifications", headers=hdrs, json={"name": "New"}),
            await client.delete(f"{base}/certifications/{cert.id}", headers=hdrs),
        ]
        if status is None:
            assert [r.status_code for r in writes] == [204, 204, 201, 204]
            continue
        for resp in writes:
            assert resp.status_code == status, resp.text
            assert resp.json()["detail"]["code"] == code
        await db.refresh(worker)
        profile = await db.get(WorkerProfile, worker.id, populate_existing=True)
        assert worker.job_title is None and profile.trade is None
        assert list(await db.scalars(select(WorkerCertification.name).where(
            WorkerCertification.person_id == worker.id))) == ["OSHA 10"]
    # and reading the one they may only look at still works
    assert (await client.get(f"/workers/{theirs.id}", headers=hdrs)).status_code == 200


async def test_a_vendor_viewer_who_is_a_worker_sees_only_themself(client, db, seeded_user):
    """vendor_viewer has no workers:view; the worker role shows a worker
    their own row and no one else's."""
    [pa] = await _partners(db, "VendA")
    mate = await _supplied(db, pa, "Mate")
    hdrs, me = await _vendor_login(db, client, "me@test.example.com",
                                   ("vendor_viewer", pa), worker_of=pa)
    listed = [w["person_id"] for w in (await client.get("/workers", headers=hdrs)).json()]
    assert listed == [str(me.id)]
    assert (await client.get(f"/workers/{me.id}", headers=hdrs)).status_code == 200
    resp = await client.get(f"/workers/{mate.id}", headers=hdrs)
    assert resp.status_code == 404
    assert resp.json()["detail"]["code"] == "person_not_found"


async def test_a_rank_from_another_partner_does_not_reach_a_worker(
        client, db, seeded_user):
    """Editing a worker's login details or status compares the caller's rank
    at the worker's own partner."""
    pa, pb = await _partners(db, "VendA", "VendB")
    worker = await _supplied(db, pa, "Wanda", email="wanda@test.example.com")
    # the same override for both, so only the rank tells them apart
    outside, _ = await _vendor_login(db, client, "outside@test.example.com",
                                     ("vendor_viewer", pa), ("vendor_owner", pb),
                                     overrides=("view", "change"))
    owner, _ = await _vendor_login(db, client, "owner@test.example.com",
                                   ("vendor_owner", pa), overrides=("change",))
    person, profile = f"/workers/{worker.id}/person", f"/workers/{worker.id}/profile"
    for resp in (await client.patch(person, headers=outside, json={"job_title": "x"}),
                 await client.put(profile, headers=outside, json={"status": "standby"})):
        assert resp.status_code == 403, resp.text
        assert resp.json()["detail"]["code"] == "rank_too_low"
    assert (await client.patch(person, headers=owner,
                               json={"job_title": "Lead"})).status_code == 204
    assert (await client.put(profile, headers=owner,
                             json={"status": "standby"})).status_code == 204


async def test_a_workers_rank_elsewhere_still_protects_their_login(
        client, db, seeded_user):
    """Blacklisting ends a login that works everywhere, so the worker's
    highest role anywhere still counts."""
    pa, pb = await _partners(db, "VendA", "VendB")
    worker = await _supplied(db, pa, "Wanda", email="wanda@test.example.com")
    db.add(PersonRole(person_id=worker.id, role="vendor_owner", partner_id=pb.id))
    await db.commit()
    owner, _ = await _vendor_login(db, client, "owner@test.example.com",
                                   ("vendor_owner", pa), overrides=("change",))
    resp = await client.put(f"/workers/{worker.id}/profile", headers=owner,
                            json={"status": "blacklist", "status_note": "No show"})
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "rank_too_low"


# ── only staff change a worker's partner (SS-675) ───────────────────


async def _admin_here_owner_there(db, client):
    """Partners P1 and P2, a P1 worker with a login who is also an admin
    contact there (rank 20), and a login that is an admin at P1 and an owner
    at P2, both allowed to change workers."""
    p1, p2 = await _partners(db, "VendOne", "VendTwo")
    await _grant_workers(db, "vendor_admin", "change")
    await _grant_workers(db, "vendor_owner", "change")
    worker = await _supplied(db, p1, "Wanda", email="wanda@test.example.com")
    db.add(PersonRole(person_id=worker.id, role="vendor_admin", partner_id=p1.id))
    await db.commit()
    hdrs, _ = await _vendor_login(db, client, "both@test.example.com",
                                  ("vendor_admin", p1), ("vendor_owner", p2))
    return p1, p2, worker, hdrs


async def test_moving_a_worker_to_borrow_a_higher_rank_is_refused(client, db, seeded_user):
    """The partner on file decides whose rank counts, so a contact can't move
    their worker to where they rank higher and blacklist them from there."""
    p1, p2, worker, hdrs = await _admin_here_owner_there(db, client)
    url = f"/workers/{worker.id}/profile"
    blacklist = {"status": "blacklist", "status_note": "No show"}

    for body in ({"partner_id": str(p2.id)}, {"partner_id": None},
                 {"partner_id": str(p2.id), "trade": "racking", **blacklist}):
        resp = await client.put(url, headers=hdrs, json=body)
        assert resp.status_code == 403, resp.text
        assert resp.json()["detail"] == {"code": "staff_only_field", "field": "partner_id"}
    resp = await client.put(url, headers=hdrs, json=blacklist)
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "rank_too_low"

    profile = await db.get(WorkerProfile, worker.id, populate_existing=True)
    assert (profile.partner_id, profile.trade, profile.status) == (p1.id, None, "active")
    account = await db.get(UserAccount, worker.id, populate_existing=True)
    assert account.disabled_at is None


async def test_a_form_that_repeats_the_partner_still_saves(client, db, seeded_user):
    p1, _p2, worker, hdrs = await _admin_here_owner_there(db, client)
    resp = await client.put(f"/workers/{worker.id}/profile", headers=hdrs,
                            json={"partner_id": str(p1.id), "trade": "racking"})
    assert resp.status_code == 204, resp.text
    profile = await db.get(WorkerProfile, worker.id, populate_existing=True)
    assert (profile.partner_id, profile.trade) == (p1.id, "racking")


async def test_staff_still_move_a_worker(client, db, seeded_user):
    _p1, p2, worker, _hdrs = await _admin_here_owner_there(db, client)
    staff = await _headers(client)
    for partner_id in (p2.id, None):
        resp = await client.put(f"/workers/{worker.id}/profile", headers=staff,
                                json={"partner_id": partner_id and str(partner_id)})
        assert resp.status_code == 204, resp.text
        profile = await db.get(WorkerProfile, worker.id, populate_existing=True)
        assert profile.partner_id == partner_id
