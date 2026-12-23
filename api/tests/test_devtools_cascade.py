"""Cascade delete: the schema walk that decides what else dies with a
reconcile target, and the endpoints that preview and run it."""

import re
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import CheckConstraint, select, text

from serversherpa.config import get_settings
from serversherpa.db.models import (
    AccessGroup, AccessGroupMember, AuditLog, AuthSession,
    PendingDelete, Person, PersonRole, TimeEntry, UserAccount, WorkerProfile,
)
from serversherpa.devtools.cascade import plan_cascade
from serversherpa.security.passwords import hash_password
from tests.test_devtools import login, set_role


async def _developer(db, client, seeded_user):
    await set_role(db, seeded_user.id, "developer")
    return await login(client)


async def _person_with_everything(db, *, first="Doomed", last="Person"):
    """A person carrying one row in each shape the walk must handle: a
    required dependent (user_accounts), a transitive dependent that FKs the
    dependent rather than the person (auth_sessions), a self-reference
    inside that table (replaced_by), plain required dependents, and a
    business record (time_entries)."""
    person = Person(first_name=first, last_name=last)
    db.add(person)
    await db.flush()
    db.add(UserAccount(
        person_id=person.id, email=f"{first.lower()}@test.example.com",
        password_hash=hash_password(
            "CorrectHorse9!",
            pepper=get_settings().password_pepper.get_secret_value()),
        password_updated_at=datetime.now(UTC)))
    db.add(PersonRole(person_id=person.id, role="staff"))
    db.add(WorkerProfile(person_id=person.id, status="active"))
    group = AccessGroup(name=f"Group {first}")
    db.add(group)
    await db.flush()
    db.add(AccessGroupMember(group_id=group.id, person_id=person.id))
    # approved_by=person.id (alongside person_id=person.id) makes this one
    # row both purged (via person_id) and cleared (via approved_by).
    db.add(TimeEntry(person_id=person.id, approved_by=person.id,
                     clock_in_at=datetime.now(UTC)))
    await db.flush()
    first_session = AuthSession(
        person_id=person.id, family_id=uuid.uuid4(), token_hash=f"{first}-a",
        expires_at=datetime.now(UTC))
    db.add(first_session)
    await db.flush()
    db.add(AuthSession(
        person_id=person.id, family_id=uuid.uuid4(), token_hash=f"{first}-b",
        expires_at=datetime.now(UTC), replaced_by=first_session.id,
        rotated_at=datetime.now(UTC)))
    db.add(AuditLog(actor_person_id=person.id, entity_type="person",
                    entity_id=str(person.id), action="person.create", changes={}))
    await db.commit()
    return person


def _step(plan, table, column=None):
    for s in plan.steps:
        if s.table == table and (column is None or s.column == column):
            return s
    return None


async def test_plan_classifies_every_reference_shape(db, seeded_user):
    person = await _person_with_everything(db)

    plan = await plan_cascade(db, Person, person.id,
                              entity_type="person", label="Doomed Person")

    assert plan.blocked == []
    # required dependents are purged
    for table in ("user_accounts", "person_roles", "worker_profiles",
                  "access_group_members", "time_entries"):
        step = _step(plan, table)
        assert step is not None, f"{table} missing from plan"
        assert step.action == "purge", f"{table} should purge, got {step.action}"
    # auth_sessions FKs user_accounts.person_id, not people.id — depth 1
    sessions = _step(plan, "auth_sessions", "person_id")
    assert sessions is not None and sessions.action == "purge"
    assert sessions.depth == 1
    assert sessions.count == 2
    # the self-reference inside auth_sessions needs no step at all: both
    # rows are purged by the same DELETE statement, so the plain NO ACTION
    # foreign key on replaced_by is satisfied without ever nulling it
    assert _step(plan, "auth_sessions", "replaced_by") is None
    # nullable provenance columns are cleared
    assert _step(plan, "audit_log").action == "clear"
    assert plan.total_rows_deleted >= 7


async def test_plan_reports_database_handled_foreign_keys(db, seeded_user):
    """notification_group_members.person_id declares ON DELETE CASCADE, so
    the database removes it — the plan must say so instead of purging it."""
    from serversherpa.db.models import NotificationGroup, NotificationGroupMember

    person = Person(first_name="Notified", last_name="Person")
    db.add(person)
    group = NotificationGroup(name="Ops", description="", enabled=True)
    db.add_all([person, group])
    await db.flush()
    db.add(NotificationGroupMember(group_id=group.id, person_id=person.id))
    await db.commit()

    plan = await plan_cascade(db, Person, person.id,
                              entity_type="person", label="Notified Person")

    step = _step(plan, "notification_group_members", "person_id")
    assert step is not None
    assert step.action == "db_cascade"
    assert step.count == 1


async def test_plan_never_purges_the_audit_log(db, seeded_user):
    person = Person(first_name="Audited", last_name="Person")
    db.add(person)
    await db.flush()
    db.add(AuditLog(actor_person_id=person.id, entity_type="person",
                    entity_id=str(person.id), action="person.update", changes={}))
    await db.commit()

    plan = await plan_cascade(db, Person, person.id,
                              entity_type="person", label="Audited Person")

    step = _step(plan, "audit_log")
    assert step.action == "clear"
    assert all(s.action != "purge" or s.table != "audit_log" for s in plan.steps)


async def test_plan_refuses_to_take_another_deletable_record_with_it(db, seeded_user):
    """Nothing in today's schema requires one reconcile-able entity to point
    at another, so this pins the guard directly: name a table the walk will
    reach as protected and it must refuse rather than purge."""
    person = await _person_with_everything(db, first="Protected")

    plan = await plan_cascade(
        db, Person, person.id, entity_type="person", label="Protected Person",
        protected_tables=frozenset({"user_accounts"}))

    assert any("user_accounts" in reason for reason in plan.blocked)
    assert _step(plan, "user_accounts") is None


async def test_plan_blocks_when_depth_is_exhausted(db, seeded_user):
    person = await _person_with_everything(db, first="Shallow")

    plan = await plan_cascade(db, Person, person.id, entity_type="person",
                              label="Shallow Person", max_depth=0)

    assert plan.blocked != []
    assert any("depth" in reason.lower() for reason in plan.blocked)


async def test_execute_removes_exactly_the_planned_rows(db, seeded_user):
    from sqlalchemy import delete as sa_delete

    from serversherpa.devtools.cascade import execute_cascade

    doomed = await _person_with_everything(db, first="Doomed")
    keeper = await _person_with_everything(db, first="Keeper")

    result = await execute_cascade(db, Person, doomed.id)
    # ORM-level delete (not Person.__table__): this synchronizes the
    # session so the identity map's cached `doomed` doesn't shadow the
    # deletion for the db.get() below.
    await db.execute(sa_delete(Person).where(Person.id == doomed.id))
    await db.commit()

    assert result["deleted_rows"]["user_accounts"] == 1
    assert result["deleted_rows"]["auth_sessions"] == 2
    assert result["deleted_rows"]["time_entries"] == 1
    # time_entries.approved_by=person.id on the person's own time entry (see
    # _person_with_everything) is both cleared and, on the same row,
    # purged via person_id: clears run before purges, so both happen and
    # the row counts in both.
    assert result["cleared_references"]["time_entries.approved_by"] == 1
    assert result["cleared_references"]["audit_log.actor_person_id"] == 1
    assert await db.get(Person, doomed.id) is None
    for model, col in ((UserAccount, UserAccount.person_id),
                       (PersonRole, PersonRole.person_id),
                       (WorkerProfile, WorkerProfile.person_id),
                       (AccessGroupMember, AccessGroupMember.person_id),
                       (TimeEntry, TimeEntry.person_id),
                       (AuthSession, AuthSession.person_id)):
        assert (await db.scalars(select(model).where(col == doomed.id))).first() is None
    # the untouched neighbour keeps every one of its rows
    for model, col in ((UserAccount, UserAccount.person_id),
                       (PersonRole, PersonRole.person_id),
                       (TimeEntry, TimeEntry.person_id)):
        assert (await db.scalars(select(model).where(col == keeper.id))).first() is not None
    assert (await db.scalars(
        select(AuthSession).where(AuthSession.person_id == keeper.id))).all()


async def test_execute_refuses_a_blocked_plan(db, seeded_user):
    from serversherpa.devtools.cascade import CascadeBlocked, execute_cascade

    person = await _person_with_everything(db, first="Blocked")

    try:
        await execute_cascade(db, Person, person.id, max_depth=0)
    except CascadeBlocked as exc:
        assert exc.reasons != []
    else:
        raise AssertionError("expected CascadeBlocked")

    # execute_cascade refuses before issuing a single statement, so there
    # is nothing to roll back — the person and account are untouched as-is.
    assert await db.get(Person, person.id) is not None
    assert (await db.scalars(
        select(UserAccount).where(UserAccount.person_id == person.id))).first() is not None


async def _marker(db, person, label, entity_type="person"):
    marker = PendingDelete(entity_type=entity_type, entity_id=person.id,
                           entity_label=label)
    db.add(marker)
    await db.commit()
    return marker


async def test_preview_lists_the_plan(client, db, seeded_user):
    hdrs = await _developer(db, client, seeded_user)
    person = await _person_with_everything(db, first="Preview")
    marker = await _marker(db, person, "Preview Person")

    resp = await client.get(
        f"/devtools/pending-deletes/{marker.id}/cascade-preview", headers=hdrs)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["label"] == "Preview Person"
    assert body["blocked"] == []
    assert body["total_rows_deleted"] >= 7
    by_table = {(s["table"], s["column"]): s for s in body["steps"]}
    assert by_table[("user_accounts", "person_id")]["action"] == "purge"
    assert by_table[("auth_sessions", "person_id")]["depth"] == 1
    assert by_table[("audit_log", "actor_person_id")]["action"] == "clear"
    # purges sort ahead of clears so the destructive rows read first
    assert body["steps"][0]["action"] == "purge"


async def test_preview_404s_for_an_unknown_marker(client, db, seeded_user):
    hdrs = await _developer(db, client, seeded_user)
    resp = await client.get(
        f"/devtools/pending-deletes/{uuid.uuid4()}/cascade-preview", headers=hdrs)
    assert resp.status_code == 404
    assert resp.json()["detail"]["code"] == "marker_not_found"


async def test_cascade_delete_destroys_everything_and_audits(client, db, seeded_user):
    hdrs = await _developer(db, client, seeded_user)
    person = await _person_with_everything(db, first="Gone")
    marker = await _marker(db, person, "Gone Person")
    person_id, marker_id = person.id, marker.id

    resp = await client.post(
        f"/devtools/pending-deletes/{marker_id}/cascade-delete", headers=hdrs,
        json={"confirm_label": "Gone Person"})

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"deleted": 1, "failed": []}
    # the delete ran in the API's own session; ours still holds the
    # pre-delete identity map (expire_on_commit=False), same as every
    # other post-reconcile db.get() check in test_pending_deletes_api.py.
    # The ids are read above, before expiring, so accessing them below
    # doesn't itself trigger a synchronous refresh of an expired instance.
    db.expire_all()
    assert await db.get(Person, person_id) is None
    assert await db.get(PendingDelete, marker_id) is None
    assert (await db.scalars(
        select(AuthSession).where(AuthSession.person_id == person_id))).first() is None

    log = await db.scalar(
        select(AuditLog).where(AuditLog.action == "cascade_delete"))
    assert log is not None
    assert log.entity_id == str(person_id)
    assert log.changes["label"] == "Gone Person"
    assert log.changes["deleted_rows"]["user_accounts"] == 1


async def test_cascade_delete_requires_the_exact_label(client, db, seeded_user):
    hdrs = await _developer(db, client, seeded_user)
    person = await _person_with_everything(db, first="Safe")
    marker = await _marker(db, person, "Safe Person")
    person_id, marker_id = person.id, marker.id

    resp = await client.post(
        f"/devtools/pending-deletes/{marker_id}/cascade-delete", headers=hdrs,
        json={"confirm_label": "safe person"})

    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "label_mismatch"
    assert await db.get(Person, person_id) is not None

    # surrounding whitespace is forgiven
    resp = await client.post(
        f"/devtools/pending-deletes/{marker_id}/cascade-delete", headers=hdrs,
        json={"confirm_label": "  Safe Person  "})
    assert resp.status_code == 200, resp.text
    db.expire_all()
    assert await db.get(Person, person_id) is None


async def test_cascade_delete_refuses_a_marker_without_a_label(client, db, seeded_user):
    hdrs = await _developer(db, client, seeded_user)
    person = await _person_with_everything(db, first="Nameless")
    marker = await _marker(db, person, "")

    resp = await client.post(
        f"/devtools/pending-deletes/{marker.id}/cascade-delete", headers=hdrs,
        json={"confirm_label": ""})

    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "label_unavailable"
    assert await db.get(Person, person.id) is not None


async def test_references_report_marks_database_handled_foreign_keys(
        client, db, seeded_user):
    """The failure list used to present an ON DELETE CASCADE reference as a
    blocker; it never was."""
    from serversherpa.db.models import NotificationGroup, NotificationGroupMember

    hdrs = await _developer(db, client, seeded_user)
    person = Person(first_name="Reported", last_name="Person")
    group = NotificationGroup(name="Ops2", description="", enabled=True)
    db.add_all([person, group])
    await db.flush()
    db.add(NotificationGroupMember(group_id=group.id, person_id=person.id))
    db.add(PersonRole(person_id=person.id, role="staff"))
    marker = await _marker(db, person, "Reported Person")

    resp = await client.post(
        f"/devtools/pending-deletes/{marker.id}/reconcile", headers=hdrs)

    failure = resp.json()["failed"][0]
    refs = {(r["table"], r["column"]): r for r in failure["references"]}
    assert refs[("notification_group_members", "person_id")]["db_handled"] is True
    assert refs[("person_roles", "person_id")]["db_handled"] is False


async def test_cascade_delete_404s_for_an_unknown_marker(client, db, seeded_user):
    hdrs = await _developer(db, client, seeded_user)
    resp = await client.post(
        f"/devtools/pending-deletes/{uuid.uuid4()}/cascade-delete", headers=hdrs,
        json={"confirm_label": "whatever"})
    assert resp.status_code == 404
    assert resp.json()["detail"]["code"] == "marker_not_found"


async def test_cascade_delete_409s_when_the_plan_is_blocked(client, db, seeded_user):
    """processed_scans.person_id is nullable but check-guarded by
    processed_scans_match_target_chk (a scan matched to a person can't have
    its person_id nulled without tripping the CHECK), so collect_levels
    refuses it outright — a real block, nothing mocked."""
    from serversherpa.db.models import ProcessedScan

    hdrs = await _developer(db, client, seeded_user)
    person = Person(first_name="Blocked", last_name="Person")
    db.add(person)
    await db.flush()
    db.add(ProcessedScan(
        scanned_value="x", scan_type="rfid", scanned_at=datetime.now(UTC),
        match_type="person", person_id=person.id, processed_at=datetime.now(UTC)))
    marker = await _marker(db, person, "Blocked Person")
    person_id, marker_id = person.id, marker.id

    resp = await client.post(
        f"/devtools/pending-deletes/{marker_id}/cascade-delete", headers=hdrs,
        json={"confirm_label": "Blocked Person"})

    assert resp.status_code == 409, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "cascade_blocked"
    reason = ("processed_scans.person_id is kept non-null by a database rule, so the "
              "cascade will not touch the processed_scans rows blocking it")
    assert detail["reasons"] == [reason]

    db.expire_all()
    assert await db.get(Person, person_id) is not None
    assert await db.get(PendingDelete, marker_id) is not None
    assert await db.scalar(
        select(AuditLog).where(AuditLog.action == "cascade_delete")) is None


async def test_cascade_delete_rolls_back_the_audit_row_on_fk_violation(
        client, db, seeded_user, monkeypatch):
    """A seam, not a fake exception: execute_cascade is monkeypatched to a
    no-op, so the target's own required person_roles dependent is left
    behind and Postgres raises a real fk_violation deleting the person row
    before the route ever reaches its audit() call. The empty audit-row
    check is the point of this test — it guards against an audit row
    surviving ANY failed cascade delete, this one included: whether the
    failure happens before audit() runs (as here) or after it but before
    commit, the failed savepoint must leave no audit row behind."""
    from serversherpa.api.routes import devtools as devtools_routes

    async def _noop_cascade(db, model, entity_id, **kwargs):
        return {"deleted_rows": {}, "cleared_references": {}}

    monkeypatch.setattr(devtools_routes, "execute_cascade", _noop_cascade)

    hdrs = await _developer(db, client, seeded_user)
    person = Person(first_name="Poisoned", last_name="Person")
    db.add(person)
    await db.flush()
    db.add(PersonRole(person_id=person.id, role="staff"))
    marker = await _marker(db, person, "Poisoned Person")
    person_id, marker_id = person.id, marker.id

    resp = await client.post(
        f"/devtools/pending-deletes/{marker_id}/cascade-delete", headers=hdrs,
        json={"confirm_label": "Poisoned Person"})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["deleted"] == 0
    assert len(body["failed"]) == 1
    failure = body["failed"][0]
    assert failure["reason"] == "fk_violation"
    refs = {(r["table"], r["column"]) for r in failure["references"]}
    assert ("person_roles", "person_id") in refs

    db.expire_all()
    assert await db.get(Person, person_id) is not None
    assert await db.get(PendingDelete, marker_id) is not None
    assert await db.scalar(
        select(AuditLog).where(AuditLog.action == "cascade_delete")) is None


async def test_plan_reports_a_set_null_foreign_key_as_db_set_null(db, seeded_user):
    """devices.session_person_id declares ON DELETE SET NULL — the plan
    must say db_set_null, distinct from both purge and db_cascade, since
    the database only detaches this reference rather than destroying the
    device row."""
    from serversherpa.db.models import Device

    person = Person(first_name="Signed", last_name="In")
    db.add(person)
    await db.flush()
    db.add(Device(device_type="router", name="Router 1",
                  session_person_id=person.id))
    await db.commit()

    plan = await plan_cascade(db, Person, person.id,
                              entity_type="person", label="Signed In")

    step = _step(plan, "devices", "session_person_id")
    assert step is not None
    assert step.action == "db_set_null"
    assert step.count == 1
    # db_set_null rows are detached, not destroyed — they must not inflate
    # either "destroyed" total
    assert plan.total_rows_deleted == 0
    assert plan.total_rows_db_deleted == 0


async def test_cascade_delete_removes_a_client_and_its_site_link(
        client, db, seeded_user):
    """The engine is generic over every DELETABLE entity type, not just
    person — proves it end to end against a client with a site link:
    site_clients.client_id has no ondelete and is part of that table's
    composite primary key (so it's required, not nullable), which purges
    it. The site on the other side of the join is never touched."""
    from serversherpa.db.models import Client, Site, SiteClient

    hdrs = await _developer(db, client, seeded_user)
    org = Client(name="Doomed Org")
    site = Site(name="Their Site")
    db.add_all([org, site])
    await db.flush()
    db.add(SiteClient(site_id=site.id, client_id=org.id))
    await db.commit()
    org_id, site_id = org.id, site.id
    marker = await _marker(db, org, "Doomed Org", entity_type="client")
    marker_id = marker.id

    resp = await client.post(
        f"/devtools/pending-deletes/{marker_id}/cascade-delete", headers=hdrs,
        json={"confirm_label": "Doomed Org"})

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"deleted": 1, "failed": []}

    db.expire_all()
    assert await db.get(Client, org_id) is None
    assert await db.get(Site, site_id) is not None
    assert (await db.execute(
        select(SiteClient).where(SiteClient.client_id == org_id))).first() is None

    log = await db.scalar(
        select(AuditLog).where(AuditLog.action == "cascade_delete",
                               AuditLog.entity_id == str(org_id)))
    assert log is not None
    assert log.changes["deleted_rows"]["site_clients"] == 1


async def test_never_purge_outranks_a_hypothetical_cascade_fk(
        db, seeded_user, monkeypatch):
    """Pins the ordering fix directly: if a table is ever added to
    NEVER_PURGE while something still references it with a required,
    non-cascading foreign key, the walk must refuse rather than purge —
    proving NEVER_PURGE is checked before, not after, the ON DELETE
    branches. person_roles is used as the stand-in table (person_id is
    required and has no ondelete), monkeypatched into NEVER_PURGE for the
    duration of this test only."""
    from serversherpa.devtools import cascade as cascade_module

    person = Person(first_name="Guarded", last_name="Person")
    db.add(person)
    await db.flush()
    db.add(PersonRole(person_id=person.id, role="staff"))
    await db.commit()

    monkeypatch.setattr(cascade_module, "NEVER_PURGE",
                        frozenset({"person_roles"}))

    plan = await plan_cascade(db, Person, person.id,
                              entity_type="person", label="Guarded Person")

    assert any("person_roles" in reason for reason in plan.blocked)
    assert _step(plan, "person_roles") is None


async def test_cascade_delete_of_a_parent_partner_releases_its_children(
        client, db, seeded_user):
    """partners.parent_id is ON DELETE SET NULL: the plan lists the step as
    db_set_null, and executing it deletes the parent but leaves the child
    in place with no parent."""
    from serversherpa.db.models import Partner

    hdrs = await _developer(db, client, seeded_user)
    parent = Partner(name="Parent Co")
    db.add(parent)
    await db.flush()
    child = Partner(name="Child Co", parent_id=parent.id)
    db.add(child)
    await db.commit()
    parent_id, child_id = parent.id, child.id
    marker = await _marker(db, parent, "Parent Co", entity_type="partner")
    marker_id = marker.id

    resp = await client.get(
        f"/devtools/pending-deletes/{marker_id}/cascade-preview", headers=hdrs)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["blocked"] == []
    step = {(s["table"], s["column"]): s for s in body["steps"]}[
        ("partners", "parent_id")]
    assert step["action"] == "db_set_null"
    assert step["count"] == 1

    resp = await client.post(
        f"/devtools/pending-deletes/{marker_id}/cascade-delete", headers=hdrs,
        json={"confirm_label": "Parent Co"})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"deleted": 1, "failed": []}

    db.expire_all()
    assert await db.get(Partner, parent_id) is None
    survivor = await db.get(Partner, child_id)
    assert survivor is not None
    assert survivor.parent_id is None


# ── contacts: rows that go with their client or partner ─────────────────


async def _delete_as_previewed(client, db, hdrs, marker_id, label):
    """Cascade-delete a marker and hold the delete to its own preview: what
    the plan lists as deleted or cleared, by us or by the database, is what
    the audit row reports, and the rows it lists as deleted are the ones that
    disappear, counted over every table. Returns the preview."""
    from serversherpa.api.routes.devtools import DELETABLE
    from serversherpa.devtools.testing.runner import _row_counts

    url = f"/devtools/pending-deletes/{marker_id}"
    plan = (await client.get(f"{url}/cascade-preview", headers=hdrs)).json()
    assert plan["blocked"] == []
    before = await _row_counts(db)

    resp = await client.post(f"{url}/cascade-delete", headers=hdrs,
                             json={"confirm_label": label})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"deleted": 1, "failed": []}

    planned = {"purge": {}, "clear": {}, "db_cascade": {}, "db_set_null": {}}
    for step in plan["steps"]:
        key = step["table"]
        if step["action"] in ("clear", "db_set_null"):
            key = f"{step['table']}.{step['column']}"
        counts = planned[step["action"]]
        counts[key] = counts.get(key, 0) + step["count"]
    log = await db.scalar(select(AuditLog).where(
        AuditLog.action == "cascade_delete",
        AuditLog.entity_id == plan["entity_id"]))
    assert log.changes == {
        "label": label,
        "deleted_rows": planned["purge"],
        "cleared_references": planned["clear"],
        "db_deleted_rows": planned["db_cascade"],
        "db_cleared_references": planned["db_set_null"],
    }
    after = await _row_counts(db)
    gone = Counter({table: before[table] - after[table] for table in before})
    gone.subtract(planned["purge"])
    gone.subtract(planned["db_cascade"])
    assert {table: count for table, count in gone.items() if count} == {
        DELETABLE[plan["entity_type"]].__tablename__: 1, "pending_deletes": 1,
        "audit_log": -1}
    assert plan["total_rows_deleted"] == sum(planned["purge"].values())
    assert plan["total_rows_cleared"] == sum(planned["clear"].values())
    assert plan["total_rows_db_deleted"] == sum(planned["db_cascade"].values())
    db.expire_all()
    return plan


async def _signed_in_with_a_code(db, person):
    """A learn site session, reached through the person and, ON DELETE
    CASCADE, through the code it was opened with."""
    from serversherpa.learning.models import LearningCode, LearningSession

    code = LearningCode(person_id=person.id, fingerprint=b"x", link_token_hash="link")
    db.add(code)
    await db.flush()
    db.add(LearningSession(person_id=person.id, code_id=code.id, token_hash="session",
                           expires_at=datetime.now(UTC) + timedelta(hours=1)))


async def _overrode_their_own_training(db, person):
    """One override that names the person twice, both times as required."""
    from serversherpa.learning.models import LearningOverride

    db.add(LearningOverride(person_id=person.id, admin_person_id=person.id, reason="other",
                            scope="day", local_day=datetime.now(UTC).date(), outstanding=[]))


async def _added_themselves_to_a_group(db, person):
    """person_id is ON DELETE CASCADE and added_by ON DELETE SET NULL."""
    from serversherpa.db.models import NotificationGroup, NotificationGroupMember

    group = NotificationGroup(name="Ops3", description="", enabled=True)
    db.add(group)
    await db.flush()
    db.add(NotificationGroupMember(
        group_id=group.id, person_id=person.id, added_by=person.id))


@pytest.mark.parametrize("give,expected", [
    (_signed_in_with_a_code, {("learning_codes", "purge", 1),
                              ("learning_sessions", "db_cascade", 1)}),
    (_overrode_their_own_training, {("learning_overrides", "purge", 1)}),
    (_added_themselves_to_a_group, {("notification_group_members", "db_cascade", 1)}),
])
async def test_a_row_reached_by_two_paths_counts_once(
        client, db, seeded_user, give, expected):
    """It counts in the first step that removes it. The session above goes when
    its code is deleted, so the later delete through person_id finds nothing."""
    hdrs = await _developer(db, client, seeded_user)
    person = Person(first_name="Twice", last_name="Linked")
    db.add(person)
    await db.flush()
    await give(db, person)
    await db.commit()
    marker_id = (await _marker(db, person, "Twice Linked")).id

    plan = await _delete_as_previewed(client, db, hdrs, marker_id, "Twice Linked")

    assert {(s["table"], s["action"], s["count"]) for s in plan["steps"]} == expected
    assert all(len(s["labels"]) == s["count"] for s in plan["steps"])


async def test_a_reference_to_a_deleted_row_is_cleared_first(client, db, seeded_user):
    """A label run goes with the person who asked for it, and the labels it
    made stay. Their run_id has no ON DELETE rule, so deleting the run first
    would be refused."""
    from serversherpa.db.models import (
        GeneratedLabel,
        Initiative,
        LabelGenerationRun,
        LabelTemplate,
    )

    hdrs = await _developer(db, client, seeded_user)
    person = Person(first_name="Lara", last_name="Labels")
    move = Initiative(name="Labeled Move", initiative_type="move")
    db.add_all([person, move])
    await db.flush()
    run = LabelGenerationRun(initiative_id=move.id, label_types=["top"],
                             status="completed", requested_by=person.id)
    template = LabelTemplate(name="Top", label_type="top", size_key="4x2", dpi_key="203",
                             language_key="zpl", kind="code", code="{asset_id}")
    db.add_all([run, template])
    await db.flush()
    label = GeneratedLabel(
        entity_type="asset", entity_id=uuid.uuid4(), initiative_id=move.id,
        label_type="top", template_id=template.id, template_version=1,
        language_key="zpl", dpi_key="203", size_key="4x2", code="X", run_id=run.id)
    db.add(label)
    await db.commit()
    label_id = label.id
    marker_id = (await _marker(db, person, "Lara Labels")).id

    plan = await _delete_as_previewed(client, db, hdrs, marker_id, "Lara Labels")

    assert {(s["table"], s["action"], s["count"]) for s in plan["steps"]} == {
        ("label_generation_runs", "purge", 1), ("generated_labels", "clear", 1)}
    assert (await db.get(GeneratedLabel, label_id)).run_id is None


async def _contact(db, *, client=None, partner=None, first="Cara", granted_by=None):
    """A person who is a contact at one org: their role there and their
    contact profile."""
    from serversherpa.db.models import ContactProfile

    person = Person(first_name=first, last_name="Contact")
    db.add(person)
    await db.flush()
    org = {"client_id": client.id} if client is not None else {"partner_id": partner.id}
    db.add(PersonRole(person_id=person.id, granted_by=granted_by, **org,
                      role="client_viewer" if client is not None else "vendor_viewer"))
    db.add(ContactProfile(person_id=person.id, org_title="Buyer", **org))
    await db.flush()
    return person


async def _roles_of(db, person_id):
    return (await db.scalars(
        select(PersonRole).where(PersonRole.person_id == person_id))).all()


async def test_cascade_delete_of_a_client_with_contacts(client, db, seeded_user):
    """person_roles.client_id and contact_profiles.client_id are nullable,
    but a CHECK requires them, so the rows go with the client. The person
    stays, and so does everything they have elsewhere."""
    from serversherpa.db.models import Client, ContactProfile

    hdrs = await _developer(db, client, seeded_user)
    org, other = Client(name="Doomed Org"), Client(name="Other Org")
    db.add_all([org, other])
    await db.flush()
    contact = await _contact(db, client=org)
    # the same person has a second role at another client, and a third
    # person has one there too
    db.add(PersonRole(person_id=contact.id, role="client_admin", client_id=other.id))
    neighbor = await _contact(db, client=other, first="Nora")
    await db.commit()
    org_id, other_id, contact_id, neighbor_id = org.id, other.id, contact.id, neighbor.id
    marker_id = (await _marker(db, org, "Doomed Org", entity_type="client")).id

    plan = await _delete_as_previewed(client, db, hdrs, marker_id, "Doomed Org")

    steps = {(s["table"], s["column"]): (s["action"], s["count"]) for s in plan["steps"]}
    assert steps == {("person_roles", "client_id"): ("purge", 1),
                     ("contact_profiles", "client_id"): ("purge", 1)}
    assert await db.get(Client, org_id) is None
    assert await db.get(Person, contact_id) is not None
    assert [r.client_id for r in await _roles_of(db, contact_id)] == [other_id]
    assert [r.client_id for r in await _roles_of(db, neighbor_id)] == [other_id]
    assert [p.person_id for p in await db.scalars(select(ContactProfile))] == [neighbor_id]


async def test_cascade_delete_of_a_partner_with_contacts(client, db, seeded_user):
    """The same for a partner. A role that was revoked there goes too, although
    person_roles_partner_scope_check would let that one be cleared: the pair is
    deleted with its partner, whatever the row's state."""
    from serversherpa.db.models import ContactProfile, Partner

    hdrs = await _developer(db, client, seeded_user)
    org = Partner(name="Doomed Movers")
    db.add(org)
    await db.flush()
    contact = await _contact(db, partner=org)
    former = Person(first_name="Fred", last_name="Former")
    db.add(former)
    await db.flush()
    db.add(PersonRole(person_id=former.id, role="vendor_owner", partner_id=org.id,
                      granted_by=seeded_user.id, revoked_by=seeded_user.id,
                      revoked_at=datetime.now(UTC)))
    await db.commit()
    org_id, contact_id, former_id = org.id, contact.id, former.id
    marker_id = (await _marker(db, org, "Doomed Movers", entity_type="partner")).id

    plan = await _delete_as_previewed(client, db, hdrs, marker_id, "Doomed Movers")

    steps = {(s["table"], s["column"]): (s["action"], s["count"]) for s in plan["steps"]}
    assert steps == {("person_roles", "partner_id"): ("purge", 2),
                     ("contact_profiles", "partner_id"): ("purge", 1)}
    assert await db.get(Partner, org_id) is None
    for person_id in (contact_id, former_id):
        assert await db.get(Person, person_id) is not None
        assert await _roles_of(db, person_id) == []
    assert (await db.scalars(select(ContactProfile))).all() == []


@pytest.mark.parametrize("kind", ["client", "partner"])
async def test_force_delete_of_a_client_with_contacts(client, db, seeded_user, kind):
    """The reference list says these rows are removed, and force removes them."""
    from serversherpa.db.models import Client, ContactProfile, Partner

    hdrs = await _developer(db, client, seeded_user)
    model = {"client": Client, "partner": Partner}[kind]
    org = model(name="Forced Org")
    db.add(org)
    await db.flush()
    contact = await _contact(db, **{kind: org})
    await db.commit()
    org_id, contact_id = org.id, contact.id
    marker_id = (await _marker(db, org, "Forced Org", entity_type=kind)).id

    resp = await client.post(
        f"/devtools/pending-deletes/{marker_id}/reconcile", headers=hdrs)
    refs = {(r["table"], r["column"]): r
            for r in resp.json()["failed"][0]["references"]}
    assert set(refs) == {("person_roles", f"{kind}_id"),
                         ("contact_profiles", f"{kind}_id")}
    for ref in refs.values():
        assert ref["purgeable"] is True
        assert ref["check_guarded"] is False
        assert ref["db_handled"] is False
        assert ref["count"] == 1

    resp = await client.post(
        f"/devtools/pending-deletes/{marker_id}/reconcile?force=true", headers=hdrs)
    assert resp.json() == {"deleted": 1, "failed": []}

    db.expire_all()
    assert await db.get(model, org_id) is None
    assert await db.get(Person, contact_id) is not None
    assert await _roles_of(db, contact_id) == []
    assert (await db.scalars(select(ContactProfile))).all() == []
    log = await db.scalar(select(AuditLog).where(AuditLog.action == "hard_delete"))
    assert log.changes == {
        "removed_association_rows": {"person_roles": 1, "contact_profiles": 1}}


# ── a move's own kiosk sign-ins end with it ─────────────────────────────


async def _kiosk_sign_in(client, path, body):
    """Sign a kiosk in and return its headers and refresh token. The token is
    taken out of the client's cookie jar, so several kiosks fit in one test."""
    resp = await client.post(path, json=body)
    assert resp.status_code == 200, resp.text
    token = client.cookies["ss_refresh"]
    client.cookies.clear()
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}, token


async def _refresh(client, token):
    resp = await client.post("/auth/refresh?client=kiosk",
                             headers={"Cookie": f"ss_refresh={token}"})
    client.cookies.clear()
    return resp


@pytest.mark.parametrize("how", ["force", "cascade"])
async def test_deleting_a_move_ends_the_kiosk_sign_ins_locked_to_it(
        client, db, seeded_user, how):
    """auth_sessions.initiative_id is the lock of a move-password sign-in, and
    NULL means "not locked". Nulling it gave the kiosk every move; the
    sessions are deleted with the move instead."""
    from serversherpa.db.models import Initiative
    from serversherpa.services import move_password

    hdrs = await _developer(db, client, seeded_user)
    client.cookies.clear()
    move = Initiative(name="Doomed Move", initiative_type="move", status="in_progress")
    other = Initiative(name="Other Move", initiative_type="move", status="in_progress")
    db.add_all([move, other])
    await db.flush()
    await move_password.set_password(db, move, "Crew-2026!", actor_id=seeded_user.id)
    await move_password.set_password(db, other, "Team-2027!", actor_id=seeded_user.id)
    await db.commit()
    move_id, other_id = move.id, other.id
    marker_id = (await _marker(db, move, "Doomed Move", entity_type="initiative")).id

    _, spent = await _kiosk_sign_in(client, "/kiosk/move-login", {"password": "Crew-2026!"})
    # a refreshed sign-in is two rows, the first pointing at the second
    renewed = await client.post("/auth/refresh?client=kiosk",
                                headers={"Cookie": f"ss_refresh={spent}"})
    locked = {"Authorization": f"Bearer {renewed.json()['access_token']}"}
    locked_token = client.cookies["ss_refresh"]
    client.cookies.clear()
    neighbor, neighbor_token = await _kiosk_sign_in(
        client, "/kiosk/move-login", {"password": "Team-2027!"})
    person, person_token = await _kiosk_sign_in(client, "/auth/login", {
        "email": "alice@test.example.com", "password": "CorrectHorse9!", "client": "kiosk"})
    other_assets = f"/kiosk/sync/assets?initiative_id={other_id}"
    assert (await client.get(other_assets, headers=locked)).status_code == 403

    url = f"/devtools/pending-deletes/{marker_id}"
    refs = {(r["table"], r["column"]): r for r in (await client.post(
        f"{url}/reconcile", headers=hdrs)).json()["failed"][0]["references"]}
    ref = refs[("auth_sessions", "initiative_id")]
    assert (ref["purgeable"], ref["check_guarded"], ref["count"]) == (True, False, 2)
    if how == "cascade":
        plan = await _delete_as_previewed(client, db, hdrs, marker_id, "Doomed Move")
        assert {(s["table"], s["column"], s["action"], s["count"])
                for s in plan["steps"]} == {("auth_sessions", "initiative_id", "purge", 2)}
    else:
        resp = await client.post(f"{url}/reconcile?force=true", headers=hdrs)
        assert resp.json() == {"deleted": 1, "failed": []}
        log = await db.scalar(select(AuditLog).where(AuditLog.action == "hard_delete"))
        assert log.changes == {"removed_association_rows": {"auth_sessions": 2}}

    db.expire_all()
    assert await db.get(Initiative, move_id) is None
    for path in ("/auth/me", "/kiosk/setup-options", other_assets):
        resp = await client.get(path, headers=locked)
        assert (resp.status_code, resp.json()["detail"]["code"]) == (401, "session_ended"), path
    for token in (locked_token, spent):
        resp = await _refresh(client, token)
        assert (resp.status_code, resp.json()["detail"]["code"]) == (401, "invalid_session")
    # everyone else's sign-in goes on: the other move's kiosk, still locked,
    # and an ordinary kiosk session
    me = await client.get("/auth/me", headers=neighbor)
    assert me.json()["kiosk_move"]["initiative_id"] == str(other_id)
    assert (await client.get(other_assets, headers=person)).status_code == 200
    for token in (neighbor_token, person_token):
        assert (await _refresh(client, token)).status_code == 200


@pytest.mark.parametrize("via,after", [("move_password", 401), ("password", 200)])
async def test_a_move_password_station_key_ends_with_its_move(
        client, db, seeded_user, via, after):
    """Deleting a move empties the move its station keys cover. On a Time Clock
    Station no move is a valid state, one a move-password session may never
    issue a key for, so a key it did issue stops working. A person may issue
    either kind, so theirs goes on with no move."""
    from serversherpa.db.models import Device, Initiative
    from serversherpa.services import station_keys
    from tests.test_kiosk_station_key import SERIAL
    from tests.test_kiosk_station_scans import _auth, _station

    hdrs = await _developer(db, client, seeded_user)
    device, move, _ = await _station(db)
    live = await db.get(Device, device.id)
    live.station_type = "timeclock"
    key = await station_keys.issue(db, live, actor_id=None, via=via)
    move = await db.get(Initiative, move.id)
    await db.commit()
    marker_id = (await _marker(db, move, "Doomed Move", entity_type="initiative")).id
    status_url = f"/kiosk/station/timeclock/{seeded_user.id}?serial={SERIAL}"
    before = await client.get(status_url, headers=_auth(key))
    assert before.status_code != 401, before.text

    resp = await client.post(
        f"/devtools/pending-deletes/{marker_id}/reconcile?force=true", headers=hdrs)
    assert resp.json() == {"deleted": 1, "failed": []}

    resp = await client.get(status_url, headers=_auth(key))
    assert resp.status_code == after, resp.text
    if after == 401:
        assert resp.json()["detail"]["code"] == "station_key_invalid"


# ── a CHECK blocks only what it would really refuse ─────────────────────


async def _granter(db, seeded_user):
    """A person who granted roles, revoked one of them, left a client by
    removing themselves, and is a contact at another client. Returns the
    person, the two people whose roles they granted, and the client."""
    from serversherpa.db.models import Client

    org, left = Client(name="Kept Org"), Client(name="Left Org")
    db.add_all([org, left])
    await db.flush()
    granter = await _contact(db, client=org, first="Greta", granted_by=seeded_user.id)
    # "anyone may remove themselves" (stakeholders.remove_contact): granted
    # by someone else, revoked by the person the role belongs to
    db.add(PersonRole(person_id=granter.id, role="client_viewer", client_id=left.id,
                      granted_by=seeded_user.id, revoked_by=granter.id,
                      revoked_at=datetime.now(UTC)))
    active = Person(first_name="Ada", last_name="Active")
    revoked = Person(first_name="Rory", last_name="Revoked")
    db.add_all([active, revoked])
    await db.flush()
    db.add(PersonRole(person_id=active.id, role="staff", granted_by=granter.id))
    db.add(PersonRole(person_id=revoked.id, role="staff", granted_by=granter.id,
                      revoked_by=granter.id, revoked_at=datetime.now(UTC)))
    await db.commit()
    return granter, active, revoked, org


async def test_cascade_delete_of_a_person_who_granted_and_revoked_roles(
        client, db, seeded_user):
    """person_roles_revoke_pair_check mentions granted_by and revoked_by, yet
    holds whenever granted_by is empty. So a role this person granted keeps
    its row, a role they granted AND revoked keeps its row (legal only once
    both columns are empty), and their own rows go with them."""
    from serversherpa.db.models import Client, ContactProfile

    hdrs = await _developer(db, client, seeded_user)
    granter, active, revoked, org = await _granter(db, seeded_user)
    granter_id, active_id, revoked_id, org_id = granter.id, active.id, revoked.id, org.id
    marker_id = (await _marker(db, granter, "Greta Contact")).id

    plan = await _delete_as_previewed(client, db, hdrs, marker_id, "Greta Contact")

    steps = {(s["table"], s["column"]): (s["action"], s["count"]) for s in plan["steps"]}
    assert steps[("person_roles", "person_id")] == ("purge", 2)
    assert steps[("contact_profiles", "person_id")] == ("purge", 1)
    assert steps[("person_roles", "granted_by")] == ("clear", 2)
    # the role they left themselves isn't cleared: it is deleted with them
    assert steps[("person_roles", "revoked_by")] == ("clear", 1)

    assert await db.get(Person, granter_id) is None
    assert await db.get(Client, org_id) is not None
    assert (await db.scalars(select(ContactProfile))).all() == []
    [role] = await _roles_of(db, active_id)
    assert (role.granted_by, role.revoked_at) == (None, None)
    [role] = await _roles_of(db, revoked_id)
    assert (role.granted_by, role.revoked_by) == (None, None)
    assert role.revoked_at is not None      # still revoked


async def test_revoking_someone_elses_grant_is_refused_with_a_reason(
        client, db, seeded_user):
    """revoked_by can't be emptied while the row says who granted the role.
    The preview, the delete and the reference list all say so; force fails
    the same way and changes nothing."""
    hdrs = await _developer(db, client, seeded_user)
    revoker = Person(first_name="Rhea", last_name="Revoker")
    holder = Person(first_name="Hal", last_name="Holder")
    db.add_all([revoker, holder])
    await db.flush()
    db.add(PersonRole(person_id=holder.id, role="staff", granted_by=seeded_user.id,
                      revoked_by=revoker.id, revoked_at=datetime.now(UTC)))
    # one they granted, which is no obstacle
    db.add(PersonRole(person_id=holder.id, role="staff", granted_by=revoker.id))
    await db.commit()
    revoker_id, holder_id, admin_id = revoker.id, holder.id, seeded_user.id
    marker_id = (await _marker(db, revoker, "Rhea Revoker")).id
    url = f"/devtools/pending-deletes/{marker_id}"
    reason = ("person_roles.revoked_by is kept non-null by a database rule, so the "
              "cascade will not touch the person_roles rows blocking it")

    plan = (await client.get(f"{url}/cascade-preview", headers=hdrs)).json()
    assert plan["blocked"] == [reason]
    steps = {(s["table"], s["column"]): (s["action"], s["count"]) for s in plan["steps"]}
    assert steps == {("person_roles", "granted_by"): ("clear", 1)}

    resp = await client.post(f"{url}/cascade-delete", headers=hdrs,
                             json={"confirm_label": "Rhea Revoker"})
    assert resp.status_code == 409
    assert resp.json()["detail"] == {"code": "cascade_blocked", "reasons": [reason]}

    resp = await client.post(f"{url}/reconcile?force=true", headers=hdrs)
    [failure] = resp.json()["failed"]
    guarded = {r["column"]: r["check_guarded"] for r in failure["references"]}
    assert guarded == {"revoked_by": True, "granted_by": False}

    db.expire_all()
    assert await db.get(Person, revoker_id) is not None
    assert {(r.granted_by, r.revoked_by) for r in await _roles_of(db, holder_id)} == {
        (admin_id, revoker_id), (revoker_id, None)}


@pytest.mark.parametrize("backward", [False, True])
async def test_force_keeps_the_roles_a_person_granted(
        client, db, seeded_user, monkeypatch, backward):
    """Force deletes a role with its client or partner, never with the person
    who granted or revoked it. Table.foreign_keys is a set, so its order
    changes between processes: emptying revoked_by before granted_by used to
    trip person_roles_revoke_pair_check, the other way around worked."""
    from serversherpa.api.routes import devtools as devtools_routes

    real = devtools_routes.references_to
    monkeypatch.setattr(devtools_routes, "references_to", lambda table: sorted(
        real(table), key=lambda ref: (ref[0].name, ref[1].name), reverse=backward))
    hdrs = await _developer(db, client, seeded_user)
    granter = Person(first_name="Gail", last_name="Granter")
    holder = Person(first_name="Hope", last_name="Holder")
    db.add_all([granter, holder])
    await db.flush()
    db.add(PersonRole(person_id=holder.id, role="staff", granted_by=granter.id))
    db.add(PersonRole(person_id=holder.id, role="worker", granted_by=granter.id,
                      revoked_by=granter.id, revoked_at=datetime.now(UTC)))
    await db.commit()
    granter_id, holder_id = granter.id, holder.id
    marker_id = (await _marker(db, granter, "Gail Granter")).id

    resp = await client.post(
        f"/devtools/pending-deletes/{marker_id}/reconcile", headers=hdrs)
    refs = resp.json()["failed"][0]["references"]
    assert {(r["column"], r["purgeable"], r["check_guarded"]) for r in refs} == {
        ("granted_by", False, False), ("revoked_by", False, False)}

    resp = await client.post(
        f"/devtools/pending-deletes/{marker_id}/reconcile?force=true", headers=hdrs)
    assert resp.json() == {"deleted": 1, "failed": []}

    db.expire_all()
    assert await db.get(Person, granter_id) is None
    roles = await _roles_of(db, holder_id)
    assert {(r.role, r.granted_by, r.revoked_by) for r in roles} == {
        ("staff", None, None), ("worker", None, None)}
    log = await db.scalar(select(AuditLog).where(AuditLog.action == "hard_delete"))
    assert log.changes == {"nulled_references": {
        "person_roles.granted_by": 2, "person_roles.revoked_by": 1}}


async def test_a_scan_matched_to_something_else_does_not_block(client, db, seeded_user):
    """processed_scans_match_target_chk names three columns but requires only
    the one the scan matched. A person on a scan matched to an asset can go."""
    from serversherpa.db.models import Asset, ProcessedScan

    hdrs = await _developer(db, client, seeded_user)
    person = Person(first_name="Stray", last_name="Person")
    asset = Asset(name="srv-9", serial_number="SN-9")
    db.add_all([person, asset])
    await db.flush()
    scan = ProcessedScan(
        scanned_value="x", scan_type="rfid", scanned_at=datetime.now(UTC),
        match_type="asset", asset_id=asset.id, person_id=person.id,
        processed_at=datetime.now(UTC))
    db.add(scan)
    await db.commit()
    scan_id, asset_id = scan.id, asset.id
    marker_id = (await _marker(db, person, "Stray Person")).id

    await _delete_as_previewed(client, db, hdrs, marker_id, "Stray Person")

    kept = await db.get(ProcessedScan, scan_id)
    assert (kept.asset_id, kept.person_id) == (asset_id, None)


# ── force leaves ON DELETE columns to the database ──────────────────────


async def test_force_leaves_database_handled_columns_to_the_database(
        client, db, seeded_user):
    """notification_watches.initiative_id is nullable and ON DELETE CASCADE.
    Nulling it first turned a watch on one move into a watch on everything;
    the database deletes the row instead. containers.initiative_id is ON
    DELETE SET NULL and ends up empty, as before. The reference list tells
    the two apart, and the audit row records both."""
    from serversherpa.db.models import Container, Initiative, NotificationWatch

    hdrs = await _developer(db, client, seeded_user)
    move = Initiative(name="Doomed Move", initiative_type="move")
    db.add(move)
    await db.flush()
    crate = Container(name="Crate 1", initiative_id=move.id)
    # the time entry is what makes the plain reconcile fail and list references
    db.add_all([
        NotificationWatch(person_id=seeded_user.id, initiative_id=move.id,
                          kinds=["asset_status"]),
        crate,
        TimeEntry(person_id=seeded_user.id, initiative_id=move.id,
                  clock_in_at=datetime.now(UTC))])
    await db.commit()
    move_id, crate_id = move.id, crate.id
    marker_id = (await _marker(db, move, "Doomed Move", entity_type="initiative")).id

    resp = await client.post(
        f"/devtools/pending-deletes/{marker_id}/reconcile", headers=hdrs)
    refs = {(r["table"], r["column"]): r
            for r in resp.json()["failed"][0]["references"]}
    watch = refs[("notification_watches", "initiative_id")]
    assert (watch["db_handled"], watch["purgeable"], watch["check_guarded"]) == (
        True, True, False)
    boxed = refs[("containers", "initiative_id")]
    assert (boxed["db_handled"], boxed["purgeable"], boxed["check_guarded"]) == (
        True, False, False)

    resp = await client.post(
        f"/devtools/pending-deletes/{marker_id}/reconcile?force=true", headers=hdrs)
    assert resp.json() == {"deleted": 1, "failed": []}

    db.expire_all()
    assert await db.get(Initiative, move_id) is None
    assert (await db.scalars(select(NotificationWatch))).all() == []
    assert (await db.get(Container, crate_id)).initiative_id is None
    log = await db.scalar(select(AuditLog).where(AuditLog.action == "hard_delete"))
    assert log.changes == {
        "nulled_references": {"time_entries.initiative_id": 1},
        "db_deleted_rows": {"notification_watches": 1},
        "db_cleared_references": {"containers.initiative_id": 1},
    }


@pytest.mark.parametrize("how", ["force", "cascade"])
async def test_delete_of_a_partner_assigned_to_a_plan_task(client, db, seeded_user, how):
    """plan_assignments_resource_check wants exactly one of person and partner,
    so nulling partner_id could only fail. The database deletes the row."""
    from serversherpa.db.models import Initiative, Partner
    from serversherpa.plans.models import PlanAssignment, PlanTask, ProjectPlan

    hdrs = await _developer(db, client, seeded_user)
    org = Partner(name="Planned Movers")
    move = Initiative(name="Planned Move", initiative_type="move")
    db.add_all([org, move])
    await db.flush()
    plan = ProjectPlan(initiative_id=move.id, timezone="UTC", calendar={},
                       project_start=datetime(2026, 1, 5))  # noqa: DTZ001 - wall clock
    db.add(plan)
    await db.flush()
    task = PlanTask(plan_id=plan.id, position=1, name="Load")
    db.add(task)
    await db.flush()
    db.add(PlanAssignment(task_id=task.id, partner_id=org.id))
    await db.commit()
    org_id, task_id = org.id, task.id
    marker_id = (await _marker(db, org, "Planned Movers", entity_type="partner")).id

    if how == "cascade":
        await _delete_as_previewed(client, db, hdrs, marker_id, "Planned Movers")
    else:
        resp = await client.post(
            f"/devtools/pending-deletes/{marker_id}/reconcile?force=true", headers=hdrs)
        assert resp.json() == {"deleted": 1, "failed": []}

    db.expire_all()
    assert await db.get(Partner, org_id) is None
    assert await db.get(PlanTask, task_id) is not None
    assert (await db.scalars(select(PlanAssignment))).all() == []


# ── an association row goes with its two sides, not with a detail ───────


async def _packed_a_crate(db):
    from serversherpa.db.models import Asset, Container, ContainerAsset

    packer = Person(first_name="Pat", last_name="Packer")
    crate = Container(name="Crate 7")
    asset = Asset(name="srv-7", serial_number="SN-7")
    db.add_all([packer, crate, asset])
    await db.flush()
    db.add(ContainerAsset(container_id=crate.id, asset_id=asset.id, added_by=packer.id,
                          last_validated_at=datetime.now(UTC)))
    return "person", packer, "container_assets", "added_by", "Crate 7"


async def _linked_a_site_and_a_client(db):
    from serversherpa.db.models import Client, Site, SiteClient

    linker = Person(first_name="Lin", last_name="Linker")
    site, org = Site(name="East Hall"), Client(name="Linked Org")
    db.add_all([linker, site, org])
    await db.flush()
    db.add(SiteClient(site_id=site.id, client_id=org.id, linked_by=linker.id))
    return "person", linker, "site_clients", "linked_by", "East Hall"


async def _site_someone_worked_at(db):
    from serversherpa.db.models import Initiative, InitiativePerson, Site

    site = Site(name="West Hall")
    worker = Person(first_name="Wes", last_name="Worker")
    move = Initiative(name="Move 7", initiative_type="move")
    db.add_all([site, worker, move])
    await db.flush()
    db.add(InitiativePerson(initiative_id=move.id, person_id=worker.id,
                            site_worked_id=site.id, rating=4))
    return "site", site, "initiative_people", "site_worked_id", "Move 7"


@pytest.mark.parametrize("how", ["force", "cascade"])
@pytest.mark.parametrize("build", [
    _packed_a_crate, _linked_a_site_and_a_client, _site_someone_worked_at])
async def test_a_detail_on_an_association_row_is_cleared_and_the_row_stays(
        client, db, seeded_user, build, how):
    """Force used to delete these rows: removing a person emptied the crates
    they had packed, and removing a site took its workers off the move."""
    hdrs = await _developer(db, client, seeded_user)
    entity_type, target, table, column, label = await build(db)
    await db.commit()
    rows = text(f"SELECT * FROM {table}")
    [before] = (await db.execute(rows)).mappings().all()
    assert before[column] == target.id
    marker_id = (await _marker(db, target, "Doomed", entity_type=entity_type)).id
    url = f"/devtools/pending-deletes/{marker_id}"

    # what the reference list says force will do
    resp = await client.post(f"{url}/reconcile", headers=hdrs)
    assert resp.json()["failed"][0]["references"] == [{
        "table": table, "column": column, "nullable": True, "purgeable": False,
        "check_guarded": False, "db_handled": False, "count": 1, "labels": [label]}]

    if how == "cascade":
        await _delete_as_previewed(client, db, hdrs, marker_id, "Doomed")
    else:
        resp = await client.post(f"{url}/reconcile?force=true", headers=hdrs)
        assert resp.json() == {"deleted": 1, "failed": []}
        log = await db.scalar(select(AuditLog).where(AuditLog.action == "hard_delete"))
        assert log.changes == {"nulled_references": {f"{table}.{column}": 1}}

    await db.rollback()
    assert (await db.execute(rows)).mappings().all() == [{**before, column: None}]


# ── the models know the database's CHECKs ───────────────────────────────

# Every CHECK on `relation` that mentions a nullable foreign key column of the
# public table of the same name: name, the columns it mentions, its SQL.
_FK_CHECKS = text("""
    SELECT con.conname, pg_get_constraintdef(con.oid),
           array_agg(att.attname::text ORDER BY att.attname)
    FROM pg_constraint con
    JOIN pg_attribute att ON att.attrelid = con.conrelid
                         AND att.attnum = ANY (con.conkey)
    WHERE con.contype = 'c' AND con.conrelid = CAST(:relation AS regclass)
    GROUP BY con.oid, con.conname
    HAVING array_agg(att.attname::text) && (
        SELECT coalesce(array_agg(col.attname::text), '{}')
        FROM pg_constraint fk
        JOIN pg_attribute col ON col.attrelid = fk.conrelid
                             AND col.attnum = ANY (fk.conkey)
        WHERE fk.contype = 'f' AND NOT col.attnotnull
          AND fk.conrelid = CAST(:public AS regclass))
""")


async def test_models_declare_every_check_on_a_nullable_fk(db):
    """The delete walk reads CHECKs off the models, so one that only the
    database knows makes a preview promise a delete that then fails. The
    model's SQL goes through Postgres too (on a temporary copy of the table):
    both sides are compared as Postgres writes them back."""
    import serversherpa.api.app  # noqa: F401 - loads every model
    from serversherpa.db.models import Base

    async def checks(relation, public):
        rows = await db.execute(_FK_CHECKS, {"relation": relation, "public": public})
        return {name: (sql, columns) for name, sql, columns in rows}

    in_database, in_models = {}, {}
    for table in (await db.scalars(text(
            "SELECT relname::text FROM pg_class WHERE relkind = 'r' "
            "AND relnamespace = 'public'::regnamespace ORDER BY relname"))).all():
        if live := await checks(f'public."{table}"', f'public."{table}"'):
            in_database[table] = live
    for table in Base.metadata.tables.values():
        declared = [c for c in table.constraints if isinstance(c, CheckConstraint)]
        if not declared:
            continue
        await db.execute(text(
            f'CREATE TEMP TABLE "copy_of_{table.name}" (LIKE public."{table.name}") '
            "ON COMMIT DROP"))
        for check in declared:
            # the walk runs this SQL over the row as it would look after
            # clearing; "table.column" would read the row as it is now
            assert not re.search(rf'\b{table.name}"?\s*\.', str(check.sqltext)), check.name
            await db.execute(text(
                f'ALTER TABLE "copy_of_{table.name}" ADD CONSTRAINT "{check.name}" '
                f"CHECK ({check.sqltext})"))
        if modeled := await checks(f'pg_temp."copy_of_{table.name}"',
                                   f'public."{table.name}"'):
            in_models[table.name] = modeled
    await db.rollback()

    assert in_models == in_database
    # the walk found something to compare, on both sides
    assert "person_roles_client_scope_check" in in_database["person_roles"]
