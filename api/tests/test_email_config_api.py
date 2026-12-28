"""The test inbox switch's config endpoints: gates, defaults, what can be
saved, and the audit row. Delivery itself is in test_mail_delivery.py."""

import pytest
from sqlalchemy import select

from serversherpa.db.models import AuditLog

from .test_assets_api import login
from .test_system_api import _developer_headers, _super_admin_headers

URL = "/system/config/email"
ADDRESS = "tester@test.example.com"
OFF = {"test_inbox_enabled": False, "test_inbox_address": ""}


def _body(enabled=True, address=ADDRESS):
    return {"test_inbox_enabled": enabled, "test_inbox_address": address}


async def _audits(db):
    return list((await db.scalars(select(AuditLog).where(
        AuditLog.action == "email_config_update"))).all())


def _address_error(resp):
    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "invalid_email_config"
    return detail["fields"]["test_inbox_address"]


async def test_gates(client, db, seeded_user):
    staff = await login(client)
    sa = await _super_admin_headers(db, client)
    for headers in (staff, sa):
        assert (await client.get(URL, headers=headers)).status_code == 403
        assert (await client.put(URL, headers=headers,
                                 json=_body())).status_code == 403


async def test_off_by_default(client, db, seeded_user):
    dev = await _developer_headers(db, client)
    resp = await client.get(URL, headers=dev)
    assert resp.status_code == 200
    assert resp.json() == OFF


async def test_put_saves_and_audits(client, db, seeded_user):
    dev = await _developer_headers(db, client)
    resp = await client.put(URL, headers=dev, json=_body(address=f"  {ADDRESS} "))
    assert resp.status_code == 200, resp.text
    assert resp.json() == _body()
    assert (await client.get(URL, headers=dev)).json() == _body()
    [entry] = await _audits(db)
    assert (entry.entity_type, entry.entity_id) == ("system", "email")
    assert entry.changes["test_inbox_enabled"] == {"from": False, "to": True}
    assert entry.changes["test_inbox_address"] == {"from": "", "to": ADDRESS}


async def test_same_values_write_no_audit(client, db, seeded_user):
    dev = await _developer_headers(db, client)
    resp = await client.put(URL, headers=dev, json=OFF)
    assert resp.status_code == 200, resp.text
    assert await _audits(db) == []


@pytest.mark.parametrize("blank", ["", "   "])
async def test_cannot_turn_on_without_an_address(client, db, seeded_user, blank):
    dev = await _developer_headers(db, client)
    resp = await client.put(URL, headers=dev, json=_body(address=blank))
    assert _address_error(resp) == "Enter an address first."
    assert (await client.get(URL, headers=dev)).json() == OFF


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("address", [
    "not-an-address", "a@test.example.com\nBcc: x@test.example.com"])
async def test_rejects_a_malformed_address(client, db, seeded_user, enabled, address):
    dev = await _developer_headers(db, client)
    resp = await client.put(URL, headers=dev, json=_body(enabled, address))
    assert _address_error(resp) == "Enter a valid email address."
    assert (await client.get(URL, headers=dev)).json() == OFF


async def test_can_turn_off_and_keep_the_address(client, db, seeded_user):
    dev = await _developer_headers(db, client)
    assert (await client.put(URL, headers=dev, json=_body())).status_code == 200
    resp = await client.put(URL, headers=dev, json=_body(enabled=False))
    assert resp.status_code == 200, resp.text
    assert resp.json() == _body(enabled=False)


@pytest.mark.parametrize("body", [
    {"test_inbox_enabled": True},
    {"test_inbox_address": ADDRESS},
    {**_body(), "extra": 1},
    _body(enabled="maybe"),
])
async def test_rejects_bad_bodies(client, db, seeded_user, body):
    dev = await _developer_headers(db, client)
    resp = await client.put(URL, headers=dev, json=body)
    assert resp.status_code == 422
