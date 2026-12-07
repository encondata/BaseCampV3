"""POST /kiosk/setup/clear: the kiosk itself takes its move, site and scan type
back to nothing, and a Time Clock (or other) station mark with its key. It
keeps the personal assignment and the config. Not read-only exempt. A
move-password session may clear only a kiosk on its own move."""

from sqlalchemy import event, select

from serversherpa.db.engine import get_engine
from serversherpa.db.models import AuditLog, Device, Initiative
from serversherpa.services import move_password as mp_svc
from tests.test_access_roles_api import login_admin
from tests.test_kiosk_config_sync import _capture
from tests.test_kiosk_setup_api import SERIAL
from tests.test_kiosk_station_setup import READER, _setup_body
from tests.test_kiosk_timeclock_setup import _code, _device, _make_key_ready, _seed, _setup
from tests.test_sites_api import login
from tests.test_system_admin_api import _admin

PW = "Crew-2026!"


async def _clear(client, hdrs, serial=SERIAL):
    return await client.post("/kiosk/setup/clear", headers=hdrs, json={"serial": serial})


async def _audits(db, device_id, action=None):
    """The device's audit rows with `action`, or all of them when None."""
    db.expire_all()
    stmt = select(AuditLog).where(AuditLog.entity_type == "device",
                                  AuditLog.entity_id == str(device_id))
    if action is not None:
        stmt = stmt.where(AuditLog.action == action)
    return (await db.scalars(stmt)).all()


async def _regular_setup(client, hdrs, s):
    return await _setup(client, hdrs, move=s["move_id"], site=s["dest_id"],
                        scan=s["scan_key"], station_type=None)


async def test_clear_setup_resets_a_timeclock_station(client, db, seeded_user):
    hdrs = await login(client)
    s = await _seed(db)
    person_id = seeded_user.id
    r = await _setup(client, hdrs, move=s["move_id"], site=s["dest_id"])
    assert r.status_code == 200, r.text
    await _make_key_ready(db, s["device_id"], person_id)
    r = await client.post("/kiosk/station-key", headers=hdrs, json={"serial": SERIAL})
    assert r.status_code == 200, r.text
    key = r.json()["key"]
    r = await client.get("/kiosk/station/sync/people", headers={"Authorization": f"Station {key}"},
                         params={"serial": SERIAL})
    assert r.status_code == 200, r.text

    r = await _clear(client, hdrs)
    assert r.status_code == 200, r.text
    assert r.json() == {"device_id": str(s["device_id"])}
    d = await _device(db, s["device_id"])
    assert d.station_type is None and d.station_key_hash is None
    assert d.current_initiative_id is None and d.site_id is None and d.scan_status is None
    r = await client.get("/kiosk/station/sync/people", headers={"Authorization": f"Station {key}"},
                         params={"serial": SERIAL})
    assert r.status_code == 401, r.text
    revoked = await _audits(db, s["device_id"], "station_key_revoke")
    assert [a.changes for a in revoked] == [{"reason": "setup_cleared"}]
    (cleared,) = await _audits(db, s["device_id"], "kiosk_setup_cleared")
    assert cleared.changes["station_type"] == {"from": "timeclock", "to": None}
    assert cleared.changes["current_initiative_id"] == {"from": str(s["move_id"]), "to": None}
    assert cleared.changes["site_id"] == {"from": str(s["dest_id"]), "to": None}


async def test_clear_setup_resets_a_regular_kiosk(client, db, seeded_user):
    hdrs = await login(client)
    s = await _seed(db)
    r = await _regular_setup(client, hdrs, s)
    assert r.status_code == 200, r.text
    r = await _clear(client, hdrs)
    assert r.status_code == 200, r.text
    d = await _device(db, s["device_id"])
    assert d.current_initiative_id is None and d.site_id is None and d.scan_status is None
    (cleared,) = await _audits(db, s["device_id"], "kiosk_setup_cleared")
    assert cleared.changes["scan_status"] == {"from": s["scan_key"], "to": None}
    assert "station_type" not in cleared.changes


async def test_clear_setup_on_a_clear_kiosk_is_a_quiet_200(client, db, seeded_user):
    hdrs = await login(client)
    s = await _seed(db)
    before = (await _device(db, s["device_id"])).updated_at
    r = await _clear(client, hdrs)
    assert r.status_code == 200, r.text
    assert r.json() == {"device_id": str(s["device_id"])}
    assert await _audits(db, s["device_id"]) == []          # no audit of any kind
    assert (await _device(db, s["device_id"])).updated_at == before


async def test_clear_setup_resets_an_rfid_station(client, db, seeded_user):
    """A laptop paired with its RFID reader: the station mark and every reader
    field go, each audited with its old value (the address as text, the
    versions as the stored object)."""
    hdrs = await login(client)
    body, device_id = await _setup_body(db)
    r = await client.post("/kiosk/setup", headers=hdrs,
                          json={**body, "station_type": "rfid", "reader": READER})
    assert r.status_code == 200, r.text
    paired_at = (await _device(db, device_id)).rfid_paired_at
    assert paired_at is not None

    r = await _clear(client, hdrs)
    assert r.status_code == 200, r.text
    d = await _device(db, device_id)
    assert d.station_type is None
    assert (d.rfid_reader_ip, d.rfid_reader_serial, d.rfid_reader_model,
            d.rfid_reader_versions, d.rfid_paired_at) == (None, None, None, None, None)
    assert d.current_initiative_id is None and d.site_id is None and d.scan_status is None
    (cleared,) = await _audits(db, device_id, "kiosk_setup_cleared")
    assert cleared.changes["station_type"] == {"from": "rfid", "to": None}
    assert cleared.changes["rfid_reader_ip"] == {"from": READER["ip"], "to": None}
    assert cleared.changes["rfid_reader_serial"] == {"from": READER["serial"], "to": None}
    assert cleared.changes["rfid_reader_model"] == {"from": READER["model"], "to": None}
    assert cleared.changes["rfid_reader_versions"] == {"from": READER["versions"], "to": None}
    assert cleared.changes["rfid_paired_at"] == {"from": str(paired_at), "to": None}


async def test_clear_setup_locks_the_device_row(client, db, seeded_user):
    """The row is read FOR UPDATE: a portal Clear Setup or a re-setup
    committed meanwhile is seen, never overwritten from a stale read."""
    hdrs = await login(client)
    s = await _seed(db)
    r = await _regular_setup(client, hdrs, s)
    assert r.status_code == 200, r.text
    engine = get_engine().sync_engine
    statements, listener = _capture()
    event.listen(engine, "before_cursor_execute", listener)
    try:
        r = await _clear(client, hdrs)
    finally:
        event.remove(engine, "before_cursor_execute", listener)
    assert r.status_code == 200, r.text
    assert [st for st in statements if "FROM devices" in st and "FOR UPDATE" in st], statements


async def test_clear_setup_closes_a_pending_portal_clear(client, db, seeded_user):
    uid = seeded_user.id
    hdrs = await login(client)
    admin = await login_admin(client, db, seeded_user)
    s = await _seed(db)
    r = await _regular_setup(client, hdrs, s)
    assert r.status_code == 200, r.text
    r = await client.post(f"/devices/{s['device_id']}/clear-setup", headers=admin)
    assert r.status_code == 200, r.text
    d = await _device(db, s["device_id"])
    request_id = str(d.setup_clear_id)
    assert d.setup_clear_id is not None

    r = await _clear(client, hdrs)
    assert r.status_code == 200, r.text
    d = await _device(db, s["device_id"])
    assert (d.setup_clear_id, d.setup_clear_requested_at, d.setup_clear_requested_by) == (
        None, None, None)
    beat = await client.post("/kiosk/heartbeat", headers=hdrs, json={
        "serial": SERIAL, "name": "Time Clock Target", "mode": "web", "version": "0.1.0",
        "sign_in": True})
    assert beat.status_code == 200, beat.text
    assert beat.json()["clear_setup"] is None
    (closed,) = await _audits(db, s["device_id"], "setup_cleared")
    assert closed.changes == {"request_id": request_id,
                              "requested_by": str(uid), "source": "kiosk"}


async def test_clear_setup_keeps_the_personal_assignment_and_config(client, db, seeded_user):
    uid = seeded_user.id
    hdrs = await login(client)
    s = await _seed(db)
    r = await _regular_setup(client, hdrs, s)
    assert r.status_code == 200, r.text
    live = await db.get(Device, s["device_id"])
    live.personal_person_id = uid
    live.config = {"label_printer": "zd421"}
    await db.commit()
    r = await _clear(client, hdrs)
    assert r.status_code == 200, r.text
    d = await _device(db, s["device_id"])
    assert d.personal_person_id == uid
    assert d.config == {"label_printer": "zd421"}


async def test_move_password_session_clears_only_its_own_move(client, db, seeded_user):
    s = await _seed(db)
    move_a = await db.get(Initiative, s["move_id"])
    await mp_svc.set_password(db, move_a, PW, actor_id=seeded_user.id)
    move_b = Initiative(name="Clear Move B", initiative_type="move", status="in_progress")
    db.add(move_b)
    await db.flush()
    other = Device(device_type="kiosk", name="Other Kiosk", serial="kiosk-clear-b",
                   current_initiative_id=move_b.id, scan_status=s["scan_key"])
    tc = Device(device_type="kiosk", name="Loose Station", serial="kiosk-clear-tc",
                sub_type="laptop", station_type="timeclock")
    live = await db.get(Device, s["device_id"])
    live.current_initiative_id = move_a.id
    db.add_all([other, tc])
    await db.commit()
    other_id, tc_id, move_b_id = other.id, tc.id, move_b.id
    login_r = await client.post("/kiosk/move-login", json={"password": PW})
    assert login_r.status_code == 200, login_r.text
    hdrs = {"Authorization": f"Bearer {login_r.json()['access_token']}"}

    r = await _clear(client, hdrs)
    assert r.status_code == 200, r.text
    assert (await _device(db, s["device_id"])).current_initiative_id is None
    audits = len(await _audits(db, s["device_id"]))
    # Its answer lost (or a step on the phone failed): Try again finds the
    # kiosk already clear, off any move, and answers the quiet 200.
    r = await _clear(client, hdrs)
    assert r.status_code == 200, r.text
    assert r.json() == {"device_id": str(s["device_id"])}
    assert len(await _audits(db, s["device_id"])) == audits
    r = await _clear(client, hdrs, "kiosk-clear-b")
    assert r.status_code == 403 and _code(r) == "move_locked"
    d = await _device(db, other_id)
    assert d.current_initiative_id == move_b_id and d.scan_status == s["scan_key"]
    r = await _clear(client, hdrs, "kiosk-clear-tc")
    assert r.status_code == 403 and _code(r) == "move_locked"
    assert (await _device(db, tc_id)).station_type == "timeclock"


async def test_clear_setup_unknown_serial_is_404(client, db, seeded_user):
    hdrs = await login(client)
    r = await _clear(client, hdrs, "no-such-kiosk")
    assert r.status_code == 404 and _code(r) == "device_not_found"


async def test_clear_setup_non_kiosk_device_is_404(client, db, seeded_user):
    hdrs = await login(client)
    db.add(Device(device_type="router", name="A router", serial="router-clear-1"))
    await db.commit()
    r = await _clear(client, hdrs, "router-clear-1")
    assert r.status_code == 404 and _code(r) == "device_not_found"


async def test_clear_setup_blocked_in_read_only_mode(client, db, seeded_user):
    hdrs = await login(client)
    s = await _seed(db)
    r = await _regular_setup(client, hdrs, s)
    assert r.status_code == 200, r.text
    admin = await _admin(db, client)
    assert (await client.put("/system/admin", headers=admin,
                             json={"read_only": True})).status_code == 200
    r = await _clear(client, hdrs)
    assert r.status_code == 423, r.text
    d = await _device(db, s["device_id"])
    assert d.current_initiative_id == s["move_id"] and d.scan_status == s["scan_key"]
