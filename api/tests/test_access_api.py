import pytest
from sqlalchemy import text

from serversherpa.db.models import (
    AccessGroup,
    PermissionOverride,
    Person,
    PersonRole,
    ResourceGroupGate,
)


async def login(client, email="alice@test.example.com", pw="CorrectHorse9!"):
    resp = await client.post("/auth/login", json={"email": email, "password": pw})
    assert resp.status_code == 200, resp.text
    d = resp.json()
    return {"Authorization": f"Bearer {d['access_token']}"}, d


async def test_summary_readable_by_staff(client, seeded_user):
    hdrs, _ = await login(client)
    resp = await client.get("/access/summary", headers=hdrs)
    assert resp.status_code == 200
    body = resp.json()
    role_names = {r["name"] for r in body["roles"]}
    assert {"developer", "founder", "admin", "staff"} <= role_names
    staff = next(r for r in body["roles"] if r["name"] == "staff")
    assert staff["matrix"]["workers"]["delete"] is True
    assert staff["member_count"] == 1


async def test_effective_self_allowed_others_blocked_for_staff(client, db, seeded_user):
    hdrs, data = await login(client)
    me_id = data["person"]["id"]
    resp = await client.get(f"/access/effective/{me_id}", headers=hdrs)
    assert resp.status_code == 200
    assert resp.json()["cells"]["workers"]["view"]["value"] is True

    other = Person(first_name="O", last_name="Ther")
    db.add(other)
    await db.flush()
    db.add(PersonRole(person_id=other.id, role="staff"))
    await db.commit()
    resp = await client.get(f"/access/effective/{other.id}", headers=hdrs)
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "not_your_record"


async def test_effective_marks_override_source(client, db, seeded_user):
    hdrs, data = await login(client)
    me_id = data["person"]["id"]
    db.add(PermissionOverride(person_id=seeded_user.id, resource="workers",
                              action="delete", allow=False))
    await db.commit()
    body = (await client.get(f"/access/effective/{me_id}", headers=hdrs)).json()
    cell = body["cells"]["workers"]["delete"]
    assert cell == {"value": False, "source": "override"}
    assert body["cells"]["workers"]["view"]["source"] == "role"


async def test_effective_floor_beats_discarded_override(client, db, seeded_user):
    """always_viewable floors view=True AFTER overrides (resolver), so a deny
    override on such a cell is discarded — the source must say floor, not
    override, because the floor is what decided the final value."""
    hdrs, data = await login(client)
    me_id = data["person"]["id"]
    db.add(PermissionOverride(person_id=seeded_user.id, resource="access",
                              action="view", allow=False))
    await db.commit()
    body = (await client.get(f"/access/effective/{me_id}", headers=hdrs)).json()
    assert body["cells"]["access"]["view"] == {"value": True, "source": "floor"}


# ── Learning off: the catalog, roles, gates and cells leave Learning out ──


async def _learning_gate(db):
    group = AccessGroup(name="Trainers")
    db.add(group)
    await db.flush()
    db.add(ResourceGroupGate(resource="learning", group_id=group.id))
    await db.commit()


async def test_summary_hides_learning_with_learning_off(learning_off, client, db, seeded_user):
    hdrs, _ = await login(client)
    stats_before = (await client.get("/access/summary", headers=hdrs)).json()["stats"]

    # a gate, a learning-only person and a learning override: none counts
    await _learning_gate(db)
    learner = Person(first_name="Only", last_name="Learning")
    db.add(learner)
    await db.flush()
    db.add(PersonRole(person_id=learner.id, role="learning_admin"))
    db.add(PermissionOverride(person_id=seeded_user.id, resource="learning",
                              action="add", allow=True))
    await db.commit()

    resp = await client.get("/access/summary", headers=hdrs)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "learning" not in {r["id"] for r in body["resources"]}
    assert all("learning" not in r["matrix"] for r in body["roles"])
    assert "learning_admin" not in {r["name"] for r in body["roles"]}
    assert all(r["gated_by"] == [] for r in body["resources"])
    assert body["stats"]["gated_resources"] == 0
    assert body["stats"]["members"] == stats_before["members"]
    assert body["stats"]["overrides"] == stats_before["overrides"]


async def test_effective_hides_learning_with_learning_off(learning_off, client, db, seeded_user):
    db.add(PersonRole(person_id=seeded_user.id, role="learning_admin"))
    db.add(PermissionOverride(person_id=seeded_user.id, resource="learning",
                              action="add", allow=True))
    await db.commit()
    hdrs, data = await login(client)
    resp = await client.get(f"/access/effective/{data['person']['id']}", headers=hdrs)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "learning" not in body["cells"]
    assert "workers" in body["cells"]
    assert body["roles"] == ["staff"]


async def test_with_learning_on_access_shows_learning(client, db, seeded_user):
    hdrs, _ = await login(client)
    body = (await client.get("/access/summary", headers=hdrs)).json()
    assert "learning" in {r["id"] for r in body["resources"]}
    assert "learning_admin" in {r["name"] for r in body["roles"]}
    staff = next(r for r in body["roles"] if r["name"] == "staff")
    assert staff["matrix"]["learning"]["view"] is True
