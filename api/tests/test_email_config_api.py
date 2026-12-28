"""The test inbox switch's config endpoints: gates, defaults, what can be
saved, and the audit row. Delivery itself is in test_mail_delivery.py."""

import asyncio

import pytest
from sqlalchemy import select

from serversherpa.db.engine import get_sessionmaker
from serversherpa.db.models import AuditLog, SystemConfig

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


async def _store(enabled, address):
    """Write the section's row directly, past the route's checks."""
    async with get_sessionmaker()() as s:
        s.add(SystemConfig(section="email", data=_body(enabled, address)))
        await s.commit()


async def _row():
    """The stored section, or None. Fails at once if a save left it locked."""
    async with get_sessionmaker()() as s:
        row = await s.get(SystemConfig, "email", with_for_update={"nowait": True})
        return None if row is None else row.data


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
    assert resp.json() == OFF
    assert await _audits(db) == []
    assert await _row() is None


@pytest.mark.parametrize("body", [
    {}, _body(), {"test_inbox_enabled": True}, {"test_inbox_address": f" {ADDRESS} "},
    {"test_inbox_enabled": None, "test_inbox_address": None}])
async def test_an_unchanged_save_answers_the_stored_values(client, db, seeded_user, body):
    await _store(True, ADDRESS)
    dev = await _developer_headers(db, client)
    resp = await client.put(URL, headers=dev, json=body)
    assert resp.status_code == 200, resp.text
    assert resp.json() == _body()
    assert await _audits(db) == []
    assert await _row() == _body()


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


@pytest.mark.parametrize("unsent", [{}, {"test_inbox_enabled": None}])
async def test_saving_the_address_leaves_the_switch_on(client, db, seeded_user, unsent):
    await _store(True, ADDRESS)
    dev = await _developer_headers(db, client)
    other = "other@test.example.com"
    resp = await client.put(URL, headers=dev, json={"test_inbox_address": other, **unsent})
    assert resp.status_code == 200, resp.text
    assert resp.json() == _body(address=other)
    assert await _row() == _body(address=other)
    [entry] = await _audits(db)
    assert entry.changes == {"test_inbox_address": {"from": ADDRESS, "to": other}}


@pytest.mark.parametrize("unsent", [{}, {"test_inbox_address": None}])
@pytest.mark.parametrize("enabled", [True, False])
async def test_saving_the_switch_keeps_the_address(client, db, seeded_user, enabled, unsent):
    await _store(not enabled, ADDRESS)
    dev = await _developer_headers(db, client)
    resp = await client.put(URL, headers=dev, json={"test_inbox_enabled": enabled, **unsent})
    assert resp.status_code == 200, resp.text
    assert resp.json() == _body(enabled)
    assert await _row() == _body(enabled)
    [entry] = await _audits(db)
    assert entry.changes == {"test_inbox_enabled": {"from": not enabled, "to": enabled}}


async def test_saving_the_address_waits_for_a_switch_being_saved(client, db, seeded_user):
    await _store(False, ADDRESS)
    dev = await _developer_headers(db, client)
    async with get_sessionmaker()() as other:
        row = await other.get(SystemConfig, "email", with_for_update=True)
        save = asyncio.create_task(
            client.put(URL, headers=dev, json={"test_inbox_address": "new@test.example.com"}))
        await asyncio.sleep(0.5)
        assert not save.done()
        row.data = _body(True)
        await other.commit()
    assert (await save).json() == _body(True, "new@test.example.com")


@pytest.mark.parametrize("blank", ["", "   "])
async def test_cannot_blank_the_address_while_on(client, db, seeded_user, blank):
    await _store(True, ADDRESS)
    dev = await _developer_headers(db, client)
    resp = await client.put(URL, headers=dev, json={"test_inbox_address": blank})
    assert _address_error(resp) == "Enter an address first."
    assert await _row() == _body()
    assert await _audits(db) == []


async def test_cannot_turn_on_with_no_stored_address(client, db, seeded_user):
    dev = await _developer_headers(db, client)
    resp = await client.put(URL, headers=dev, json={"test_inbox_enabled": True})
    assert _address_error(resp) == "Enter an address first."
    assert await _row() is None


async def test_a_malformed_stored_address_never_blocks_turning_off(client, db, seeded_user):
    await _store(True, "not-an-address")
    dev = await _developer_headers(db, client)
    resp = await client.put(URL, headers=dev, json={"test_inbox_enabled": False})
    assert resp.status_code == 200, resp.text
    assert resp.json() == _body(False, "not-an-address")


async def test_a_stored_null_shows_as_on_and_can_be_turned_off(client, db, seeded_user):
    await _store(None, None)
    dev = await _developer_headers(db, client)
    resp = await client.get(URL, headers=dev)
    assert resp.status_code == 200, resp.text
    assert resp.json() == _body(True, "")
    resp = await client.put(URL, headers=dev, json={"test_inbox_enabled": False})
    assert resp.status_code == 200, resp.text
    assert resp.json() == OFF
    assert await _row() == OFF
    [entry] = await _audits(db)
    assert entry.changes == {"test_inbox_enabled": {"from": True, "to": False}}


@pytest.mark.parametrize("body", [
    {**_body(), "extra": 1},
    _body(enabled="maybe"),
])
async def test_rejects_bad_bodies(client, db, seeded_user, body):
    dev = await _developer_headers(db, client)
    resp = await client.put(URL, headers=dev, json=body)
    assert resp.status_code == 422
