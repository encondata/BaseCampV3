"""System settings › Labels: default, PUT, audit, permissions."""
from sqlalchemy import select

from serversherpa.db.models import AuditLog
from tests.test_assets_api import login
from tests.test_system_api import _super_admin_headers

OFF = {"auto_generate_on_location_update": False}
ON = {"auto_generate_on_location_update": True}


async def _audit_row(db):
    return await db.scalar(select(AuditLog).where(AuditLog.action == "label_settings_update"))


async def test_off_by_default(client, db, seeded_user):
    hdrs = await login(client)                      # staff: settings view
    resp = await client.get("/system/labels", headers=hdrs)
    assert resp.status_code == 200, resp.text
    assert resp.json() == OFF


async def test_staff_cannot_change(client, db, seeded_user):
    hdrs = await login(client)
    resp = await client.put("/system/labels", headers=hdrs, json=ON)
    assert resp.status_code == 403


async def test_put_saves_and_audits(client, db, seeded_user):
    hdrs = await _super_admin_headers(db, client)
    resp = await client.put("/system/labels", headers=hdrs, json=ON)
    assert resp.status_code == 200, resp.text
    assert resp.json() == ON
    assert (await client.get("/system/labels", headers=hdrs)).json() == ON
    row = await _audit_row(db)
    assert row.entity_id == "labels"
    assert row.changes["auto_generate_on_location_update"] == {"from": False, "to": True}


async def test_same_value_writes_no_audit(client, db, seeded_user):
    hdrs = await _super_admin_headers(db, client)
    resp = await client.put("/system/labels", headers=hdrs, json=OFF)
    assert resp.status_code == 200, resp.text
    assert await _audit_row(db) is None


async def test_rejects_bad_values(client, db, seeded_user):
    hdrs = await _super_admin_headers(db, client)
    assert (await client.put("/system/labels", headers=hdrs,
                             json={"nope": True})).status_code == 422
    assert (await client.put("/system/labels", headers=hdrs,
                             json={"auto_generate_on_location_update": "maybe"}
                             )).status_code == 422
