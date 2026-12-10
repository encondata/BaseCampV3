"""Kiosk Setup wizard: GET /kiosk/setup-options (every move initiative
that is not complete or historical, with status label/client name/sites,
plus active asset status values) and POST /kiosk/setup (stamps the kiosk
Device's current_initiative_id/site_id/scan_status, audited). Workers hold
kiosk:view but not initiatives:view, which is why setup-options exists
instead of the kiosk calling /initiatives directly. Gated on kiosk:view;
blocked under read-only mode (it writes)."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from serversherpa.db.models import AuditLog, Client, Device, Initiative, Site, StatusValue
from tests.test_auth_kiosk_login import _client_viewer
from tests.test_sites_api import login
from tests.test_status_values_write import _make
from tests.test_system_admin_api import _admin

SERIAL = "kiosk-web-setup-1"

# a syntactically valid but meaningless site id, for requests whose
# validation is expected to fail before the site check is ever reached
DUMMY_SITE_ID = "00000000-0000-0000-0000-000000000000"


async def _seed_sites(db):
    origin = Site(name="NAP11 Hall")
    dest = Site(name="NAP22 Hall")
    db.add_all([origin, dest])
    await db.flush()
    return origin, dest


async def _seed_initiatives(db, *, origin_site=None, dest_site=None, client=None):
    now = datetime.now(UTC)
    planned = Initiative(name="NAP11 Hall Migration (demo)",
                         initiative_type="move", status="planned",
                         client_id=client.id if client else None,
                         origin_site_id=origin_site.id if origin_site else None,
                         destination_site_id=dest_site.id if dest_site else None)
    in_progress = Initiative(name="NAP7 Rack Move", initiative_type="move",
                             status="in_progress")
    on_hold = Initiative(name="Paused Move", initiative_type="move", status="on_hold")
    completed = Initiative(name="Old Move", initiative_type="move",
                           status="completed")
    cancelled = Initiative(name="Dead Move", initiative_type="move",
                           status="cancelled")
    archived = Initiative(name="Archived Move", initiative_type="move",
                          status="planned", archived_at=now)
    not_a_move = Initiative(name="Some Project", initiative_type="project",
                            status="planned")
    db.add_all([planned, in_progress, on_hold, completed, cancelled, archived, not_a_move])
    await db.flush()
    return planned, in_progress, on_hold, completed, cancelled, archived, not_a_move


async def _seed_scan_types(db):
    active = StatusValue(record_type="asset", key="setup_test_active",
                         label="Setup Test Active", color="#123456",
                         sort_order=1, is_active=True)
    inactive = StatusValue(record_type="asset", key="setup_test_inactive",
                           label="Setup Test Inactive", color="#654321",
                           sort_order=2, is_active=False)
    other_type = StatusValue(record_type="site", key="setup_test_site",
                             label="Setup Test Site", color="#abcdef",
                             sort_order=0, is_active=True)
    db.add_all([active, inactive, other_type])
    await db.flush()
    return active, inactive, other_type


async def test_setup_options_filters_initiatives_and_scan_types(client, db, seeded_user):
    hdrs = await login(client)
    planned, in_progress, on_hold, completed, cancelled, archived, not_a_move = (
        await _seed_initiatives(db))
    active, inactive, other_type = await _seed_scan_types(db)
    await db.commit()

    resp = await client.get("/kiosk/setup-options", headers=hdrs)
    assert resp.status_code == 200, resp.text
    body = resp.json()

    names = {i["name"] for i in body["initiatives"]}
    assert names == {planned.name, in_progress.name, on_hold.name}
    assert completed.name not in names
    assert cancelled.name not in names
    assert archived.name not in names
    assert not_a_move.name not in names

    keys = {s["key"] for s in body["scan_types"]}
    assert active.key in keys
    assert inactive.key not in keys
    assert other_type.key not in keys


async def test_setup_options_orders_in_progress_first_then_by_name(client, db, seeded_user):
    hdrs = await login(client)
    planned, in_progress, on_hold, *_ = await _seed_initiatives(db)
    await db.commit()

    resp = await client.get("/kiosk/setup-options", headers=hdrs)
    assert resp.status_code == 200, resp.text
    names = [i["name"] for i in resp.json()["initiatives"]]
    assert names.index(in_progress.name) < names.index(planned.name)
    assert names.index(in_progress.name) < names.index(on_hold.name)


async def test_setup_options_includes_status_label_and_client_name(client, db, seeded_user):
    hdrs = await login(client)
    client_row = Client(name="Acme Corp")
    db.add(client_row)
    await db.flush()
    planned, in_progress, on_hold, *_ = await _seed_initiatives(db, client=client_row)
    await db.commit()

    resp = await client.get("/kiosk/setup-options", headers=hdrs)
    assert resp.status_code == 200, resp.text
    by_name = {i["name"]: i for i in resp.json()["initiatives"]}

    assert by_name[planned.name]["status_label"] == "Planned"
    assert by_name[planned.name]["client_name"] == "Acme Corp"
    assert by_name[planned.name]["scheduled_start"] is None
    assert by_name[planned.name]["scheduled_end"] is None
    assert by_name[in_progress.name]["status_label"] == "In progress"
    assert by_name[in_progress.name]["client_name"] is None
    assert by_name[on_hold.name]["status_label"] == "On hold"


async def test_setup_options_includes_sites(client, db, seeded_user):
    hdrs = await login(client)
    origin, dest = await _seed_sites(db)
    both = Initiative(name="Both Sites Move", initiative_type="move",
                      status="planned", origin_site_id=origin.id,
                      destination_site_id=dest.id)
    dest_only = Initiative(name="Dest Only Move", initiative_type="move",
                           status="planned", destination_site_id=dest.id)
    db.add_all([both, dest_only])
    await db.commit()

    resp = await client.get("/kiosk/setup-options", headers=hdrs)
    assert resp.status_code == 200, resp.text
    by_name = {i["name"]: i for i in resp.json()["initiatives"]}

    both_out = by_name["Both Sites Move"]
    assert both_out["source_site"] == {"id": str(origin.id), "name": origin.name}
    assert both_out["destination_site"] == {"id": str(dest.id), "name": dest.name}

    dest_only_out = by_name["Dest Only Move"]
    assert dest_only_out["source_site"] is None
    assert dest_only_out["destination_site"] == {"id": str(dest.id), "name": dest.name}


async def test_setup_options_permission(client, db, seeded_user):
    w = await _make(db, client, "worker", "w-setup@test.example.com")
    assert (await client.get("/kiosk/setup-options", headers=w)).status_code == 200
    cv = await _client_viewer(db, client, "cv-setup@test.example.com")
    assert (await client.get("/kiosk/setup-options", headers=cv)).status_code == 403
    assert (await client.get("/kiosk/setup-options")).status_code == 401


async def test_setup_stamps_the_device_and_audits(client, db, seeded_user):
    hdrs = await login(client)
    seeded_user_id = seeded_user.id
    device = Device(device_type="kiosk", name="Kiosk Setup Target", serial=SERIAL)
    db.add(device)
    origin, dest = await _seed_sites(db)
    planned, *_ = await _seed_initiatives(db, origin_site=origin, dest_site=dest)
    active, *_ = await _seed_scan_types(db)
    await db.commit()
    device_id = device.id
    initiative_id = planned.id
    initiative_name = planned.name
    site_id = dest.id
    site_name = dest.name
    scan_key = active.key
    scan_label = active.label

    resp = await client.post("/kiosk/setup", headers=hdrs, json={
        "serial": SERIAL, "initiative_id": str(initiative_id),
        "site_id": str(site_id), "scan_status": scan_key,
    })
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["device_id"] == str(device_id)
    assert body["initiative_id"] == str(initiative_id)
    assert body["initiative_name"] == initiative_name
    assert body["site_id"] == str(site_id)
    assert body["site_name"] == site_name
    assert body["site_role"] == "destination"
    assert body["scan_status"] == scan_key
    assert body["scan_status_label"] == scan_label

    db.expire_all()
    got = await db.scalar(select(Device).where(Device.id == device_id))
    assert got.current_initiative_id == initiative_id
    assert got.site_id == site_id
    assert got.scan_status == scan_key
    assert got.updated_at is not None

    audit = await db.scalar(select(AuditLog).where(
        AuditLog.entity_type == "device", AuditLog.action == "kiosk_setup",
        AuditLog.entity_id == str(device_id)))
    assert audit is not None
    assert audit.changes == {"initiative_id": str(initiative_id), "site_id": str(site_id),
                             "scan_status": scan_key}
    assert audit.actor_person_id == seeded_user_id

    # the device list surfaces all three names through the usual joined shape
    resp = await client.get("/devices", headers=hdrs, params={"device_type": "kiosk"})
    assert resp.status_code == 200, resp.text
    item = next(i for i in resp.json() if i["id"] == str(device_id))
    assert item["current_initiative_name"] == initiative_name
    assert item["site_name"] == site_name
    assert item["scan_status_label"] == scan_label


async def test_setup_with_source_site_stamps_the_role(client, db, seeded_user):
    hdrs = await login(client)
    device = Device(device_type="kiosk", name="Kiosk Setup Source", serial=SERIAL)
    db.add(device)
    origin, dest = await _seed_sites(db)
    planned, *_ = await _seed_initiatives(db, origin_site=origin, dest_site=dest)
    active, *_ = await _seed_scan_types(db)
    await db.commit()

    resp = await client.post("/kiosk/setup", headers=hdrs, json={
        "serial": SERIAL, "initiative_id": str(planned.id),
        "site_id": str(origin.id), "scan_status": active.key,
    })
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["site_id"] == str(origin.id)
    assert body["site_role"] == "source"


async def test_worker_can_complete_setup(client, db, seeded_user):
    """A worker (the persona kiosks are actually signed into) holds
    kiosk:view and can complete setup end to end — not just an admin, as
    every other test in this file happens to use via login()."""
    hdrs = await _make(db, client, "worker", "w-setup-write@test.example.com")
    device = Device(device_type="kiosk", name="Kiosk Setup Worker", serial=SERIAL)
    db.add(device)
    origin, dest = await _seed_sites(db)
    planned, *_ = await _seed_initiatives(db, origin_site=origin, dest_site=dest)
    active, *_ = await _seed_scan_types(db)
    await db.commit()

    resp = await client.post("/kiosk/setup", headers=hdrs, json={
        "serial": SERIAL, "initiative_id": str(planned.id),
        "site_id": str(dest.id), "scan_status": active.key,
    })
    assert resp.status_code == 200, resp.text


async def test_setup_permission(client, db, seeded_user):
    device = Device(device_type="kiosk", name="Kiosk Setup Perm", serial=SERIAL)
    db.add(device)
    planned, *_ = await _seed_initiatives(db)
    active, *_ = await _seed_scan_types(db)
    await db.commit()
    body = {"serial": SERIAL, "initiative_id": str(planned.id),
           "site_id": DUMMY_SITE_ID, "scan_status": active.key}

    cv = await _client_viewer(db, client, "cv-setup2@test.example.com")
    assert (await client.post("/kiosk/setup", headers=cv, json=body)).status_code == 403
    assert (await client.post("/kiosk/setup", json=body)).status_code == 401


async def test_setup_unknown_serial_is_404(client, db, seeded_user):
    hdrs = await login(client)
    planned, *_ = await _seed_initiatives(db)
    active, *_ = await _seed_scan_types(db)
    await db.commit()

    resp = await client.post("/kiosk/setup", headers=hdrs, json={
        "serial": "kiosk-web-does-not-exist",
        "initiative_id": str(planned.id), "site_id": DUMMY_SITE_ID,
        "scan_status": active.key,
    })
    assert resp.status_code == 404, resp.text
    assert resp.json()["detail"]["code"] == "device_not_found"


async def test_setup_rejects_completed_initiative(client, db, seeded_user):
    hdrs = await login(client)
    device = Device(device_type="kiosk", name="Kiosk Setup Bad Init", serial=SERIAL)
    db.add(device)
    _, _, _, completed, _, _, _ = await _seed_initiatives(db)
    active, *_ = await _seed_scan_types(db)
    await db.commit()

    resp = await client.post("/kiosk/setup", headers=hdrs, json={
        "serial": SERIAL, "initiative_id": str(completed.id),
        "site_id": DUMMY_SITE_ID, "scan_status": active.key,
    })
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["code"] == "bad_initiative"


async def test_setup_rejects_cancelled_initiative(client, db, seeded_user):
    hdrs = await login(client)
    device = Device(device_type="kiosk", name="Kiosk Setup Bad Init Cancelled", serial=SERIAL)
    db.add(device)
    _, _, _, _, cancelled, _, _ = await _seed_initiatives(db)
    active, *_ = await _seed_scan_types(db)
    await db.commit()

    resp = await client.post("/kiosk/setup", headers=hdrs, json={
        "serial": SERIAL, "initiative_id": str(cancelled.id),
        "site_id": DUMMY_SITE_ID, "scan_status": active.key,
    })
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["code"] == "bad_initiative"


async def test_setup_accepts_an_inactive_scan_status(client, db, seeded_user):
    """An inactive status is only left out of the pickers; a kiosk that names it is
    still set up with it (Jimmy, 2026-11-27)."""
    hdrs = await login(client)
    device = Device(device_type="kiosk", name="Kiosk Setup Bad Status", serial=SERIAL)
    db.add(device)
    origin, dest = await _seed_sites(db)
    planned, *_ = await _seed_initiatives(db, origin_site=origin, dest_site=dest)
    _, inactive, _ = await _seed_scan_types(db)
    await db.commit()
    device_id, key = device.id, inactive.key

    resp = await client.post("/kiosk/setup", headers=hdrs, json={
        "serial": SERIAL, "initiative_id": str(planned.id),
        "site_id": str(origin.id), "scan_status": key,
    })
    assert resp.status_code == 200, resp.text
    db.expire_all()
    assert (await db.get(Device, device_id)).scan_status == key


async def test_setup_rejects_an_unknown_scan_status(client, db, seeded_user):
    hdrs = await login(client)
    db.add(Device(device_type="kiosk", name="Kiosk Setup Bad Status", serial=SERIAL))
    planned, *_ = await _seed_initiatives(db)
    _, _, other_type = await _seed_scan_types(db)
    await db.commit()

    for key in ("no_such_status", other_type.key):      # not a status, not an asset status
        resp = await client.post("/kiosk/setup", headers=hdrs, json={
            "serial": SERIAL, "initiative_id": str(planned.id),
            "site_id": DUMMY_SITE_ID, "scan_status": key,
        })
        assert resp.status_code == 422, resp.text
        assert resp.json()["detail"]["code"] == "bad_scan_status"


async def test_setup_rejects_site_not_on_the_move(client, db, seeded_user):
    hdrs = await login(client)
    device = Device(device_type="kiosk", name="Kiosk Setup Bad Site", serial=SERIAL)
    db.add(device)
    origin, dest = await _seed_sites(db)
    planned, *_ = await _seed_initiatives(db, origin_site=origin, dest_site=dest)
    other_site = Site(name="Unrelated Site")
    db.add(other_site)
    active, *_ = await _seed_scan_types(db)
    await db.commit()

    resp = await client.post("/kiosk/setup", headers=hdrs, json={
        "serial": SERIAL, "initiative_id": str(planned.id),
        "site_id": str(other_site.id), "scan_status": active.key,
    })
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["code"] == "bad_site"


async def test_setup_missing_site_id_is_422(client, db, seeded_user):
    hdrs = await login(client)
    device = Device(device_type="kiosk", name="Kiosk Setup No Site", serial=SERIAL)
    db.add(device)
    planned, *_ = await _seed_initiatives(db)
    active, *_ = await _seed_scan_types(db)
    await db.commit()

    resp = await client.post("/kiosk/setup", headers=hdrs, json={
        "serial": SERIAL, "initiative_id": str(planned.id), "scan_status": active.key,
    })
    assert resp.status_code == 422, resp.text


async def test_setup_blocked_in_read_only_mode(client, db, seeded_user):
    hdrs = await login(client)
    device = Device(device_type="kiosk", name="Kiosk Setup RO", serial=SERIAL)
    db.add(device)
    planned, *_ = await _seed_initiatives(db)
    active, *_ = await _seed_scan_types(db)
    await db.commit()

    admin = await _admin(db, client)
    assert (await client.put("/system/admin", headers=admin,
                             json={"read_only": True})).status_code == 200

    resp = await client.post("/kiosk/setup", headers=hdrs, json={
        "serial": SERIAL, "initiative_id": str(planned.id),
        "site_id": DUMMY_SITE_ID, "scan_status": active.key,
    })
    assert resp.status_code == 423, resp.text


# ── availability: surface filter and developer rows ──────────────────

def _avail(portal="yes", web="yes", app="yes"):
    return {"portal": portal, "kiosk_web": web, "kiosk_app": app}


async def _seed_availability_rows(db):
    db.add_all([
        StatusValue(record_type="asset", key="av_app_only", label="Av App Only",
                    color="#111111", sort_order=70,
                    availability=_avail(web="no", app="yes")),
        StatusValue(record_type="asset", key="av_web_only", label="Av Web Only",
                    color="#222222", sort_order=71,
                    availability=_avail(web="yes", app="no")),
        StatusValue(record_type="asset", key="av_dev", label="Av Dev",
                    color="#333333", sort_order=72,
                    availability=_avail(web="dev", app="dev")),
        StatusValue(record_type="asset", key="av_both", label="Av Both",
                    color="#444444", sort_order=73, availability=_avail()),
    ])
    await db.commit()


async def test_setup_options_surface_kiosk_app(client, db, seeded_user):
    hdrs = await login(client)
    await _seed_availability_rows(db)
    r = await client.get("/kiosk/setup-options?surface=kiosk_app", headers=hdrs)
    assert r.status_code == 200, r.text
    keys = [t["key"] for t in r.json()["scan_types"]]
    assert "av_app_only" in keys and "av_both" in keys
    assert "av_web_only" not in keys and "av_dev" not in keys
    assert r.json()["developer_only_included"] is False


async def test_setup_options_developer_sees_dev_rows(client, db, seeded_user):
    await _seed_availability_rows(db)
    hdrs = await _make(db, client, "developer", "av-dev@test.example.com")
    r = await client.get("/kiosk/setup-options?surface=kiosk_app", headers=hdrs)
    assert r.status_code == 200, r.text
    keys = [t["key"] for t in r.json()["scan_types"]]
    assert "av_app_only" in keys and "av_dev" in keys
    assert "av_web_only" not in keys
    assert r.json()["developer_only_included"] is True


async def test_setup_options_without_surface_needs_both_kiosks(client, db, seeded_user):
    hdrs = await login(client)
    await _seed_availability_rows(db)
    r = await client.get("/kiosk/setup-options", headers=hdrs)
    keys = [t["key"] for t in r.json()["scan_types"]]
    assert "av_app_only" not in keys and "av_web_only" not in keys
    assert "av_dev" not in keys and "av_both" in keys


async def test_setup_options_unknown_surface_is_422(client, db, seeded_user):
    hdrs = await login(client)
    for surface in ("nope", "portal", "any"):
        r = await client.get(f"/kiosk/setup-options?surface={surface}", headers=hdrs)
        assert r.status_code == 422, surface
        assert r.json()["detail"]["code"] == "unknown_surface"


async def test_setup_options_without_surface_answers_as_non_developer(client, db, seeded_user):
    """Old edge builds call without `surface` and cache every 200 in a shared cache."""
    await _seed_availability_rows(db)
    hdrs = await _make(db, client, "developer", "av-dev2@test.example.com")
    r = await client.get("/kiosk/setup-options", headers=hdrs)
    assert r.status_code == 200, r.text
    keys = [t["key"] for t in r.json()["scan_types"]]
    assert "av_dev" not in keys and "av_both" in keys
    assert r.json()["developer_only_included"] is False
    r = await client.get("/kiosk/setup-options?surface=kiosk_app", headers=hdrs)
    assert "av_dev" in [t["key"] for t in r.json()["scan_types"]]
    assert r.json()["developer_only_included"] is True


async def test_setup_options_surface_kiosk_web(client, db, seeded_user):
    hdrs = await login(client)
    await _seed_availability_rows(db)
    r = await client.get("/kiosk/setup-options?surface=kiosk_web", headers=hdrs)
    assert r.status_code == 200, r.text
    keys = [t["key"] for t in r.json()["scan_types"]]
    assert "av_web_only" in keys and "av_both" in keys
    assert "av_app_only" not in keys and "av_dev" not in keys
    assert r.json()["developer_only_included"] is False
