import json

import httpx

from edge import laptop_setup
from tests.conftest import make_session

ASSETS = "/kiosk/sync/assets?initiative_id=m-1"


def _online_as(app):
    app.state.upstream.save_session("p-1", refresh_token="r1", access_token="a1", expires_in=900)


async def test_get_forwarded_as_person_and_cached(app, client, cloud):
    _online_as(app)
    route = cloud.get(ASSETS).respond(200, json={"assets": [1]})
    r = await client.get(ASSETS, headers=make_session(app))
    assert r.json() == {"assets": [1]}
    assert route.calls[0].request.headers["authorization"] == "Bearer a1"
    assert app.state.store.one("SELECT 1 FROM cache WHERE key=?", (ASSETS,))


async def test_offline_serves_cache_with_marker(app, client, cloud):
    _online_as(app)
    cloud.get(ASSETS).respond(200, json={"assets": [1]})
    hdrs = make_session(app)
    await client.get(ASSETS, headers=hdrs)
    cloud.get(ASSETS).mock(side_effect=httpx.ConnectError("down"))
    r = await client.get(ASSETS, headers=hdrs)
    assert r.status_code == 200 and r.json() == {"assets": [1]}
    assert r.headers["x-edge-cache"] == "hit"


async def test_offline_signed_in_person_without_cloud_session_reads_shared_cache(app, client):
    app.state.store.run("INSERT INTO cache VALUES (?, 200, ?, 'now')",
                        (ASSETS, json.dumps({"assets": [2]})))
    r = await client.get(ASSETS, headers=make_session(app, person_id="p-9"))
    assert r.json() == {"assets": [2]}


async def test_cacheable_kiosk_reads_need_a_session(client):
    r = await client.get(ASSETS)
    assert r.status_code == 401


async def test_move_locked_session_cannot_read_another_moves_cache(app, client):
    app.state.store.run("INSERT INTO cache VALUES (?, 200, '{}', 'now')",
                        ("/kiosk/sync/assets?initiative_id=m-2",))
    hdrs = make_session(app, kiosk_move={"initiative_id": "m-1", "name": "Move"})
    r = await client.get("/kiosk/sync/assets?initiative_id=m-2", headers=hdrs)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "move_locked"


async def test_offline_setup_options_filtered_for_move_session(app, client):
    body = {"initiatives": [{"id": "m-1"}, {"id": "m-2"}], "scan_types": [],
            "sites": [{"id": "s-1", "name": "Dock 4"}, {"id": "s-2", "name": "Yard"}]}
    app.state.store.run("INSERT INTO cache VALUES ('/kiosk/setup-options?surface=kiosk_web', 200, ?, 'now')",
                        (json.dumps(body),))
    hdrs = make_session(app, kiosk_move={"initiative_id": "m-1", "name": "Move"})
    r = await client.get("/kiosk/setup-options?surface=kiosk_web", headers=hdrs)
    assert [i["id"] for i in r.json()["initiatives"]] == ["m-1"]
    # as online: a move-password session gets no site list (it can't set up with no move)
    assert r.json()["sites"] == []
    r = await client.get("/kiosk/setup-options?surface=kiosk_web", headers=make_session(app))
    assert [s["id"] for s in r.json()["sites"]] == ["s-1", "s-2"]


async def test_online_only_write_offline_is_edge_offline(app, client, cloud):
    _online_as(app)
    cloud.post("/kiosk/assets/a-1/rfid").mock(side_effect=httpx.ConnectError("down"))
    r = await client.post("/kiosk/assets/a-1/rfid", json={"rfid_tag": "E2"},
                          headers=make_session(app))
    assert r.status_code == 503 and r.json()["detail"]["code"] == "edge_offline"


async def test_sign_out_offline_is_204(app, client):
    r = await client.post("/kiosk/sign-out", json={"serial": "x"}, headers=make_session(app))
    assert r.status_code == 204


async def test_heartbeat_body_rewritten_to_edge_identity(app, client, cloud):
    _online_as(app)
    route = cloud.post("/kiosk/heartbeat").respond(200, json={"registration": "ok"})
    await client.post("/kiosk/heartbeat", headers=make_session(app),
                      json={"serial": "browser", "name": "Browser", "mode": "web", "version": "1"})
    sent = json.loads(route.calls[0].request.content)
    ident = app.state.identity
    assert (sent["serial"], sent["name"], sent["mode"]) == (ident.serial, ident.name, "laptop")


async def test_signed_in_online_without_cloud_session_must_sign_in_again(app, client, cloud):
    cloud.get("/system/status").respond(200, json={})
    await app.state.upstream.probe()
    r = await client.post("/kiosk/assets/a-1/rfid", json={}, headers=make_session(app))
    # 403, not 401: the edge session is fine, so the kiosk must not sign the person out
    assert r.status_code == 403 and r.json()["detail"]["code"] == "cloud_sign_in_required"


async def test_anonymous_requests_forwarded_and_cloud_cookies_stripped(client, cloud):
    cloud.get("/system/status").respond(200, json={"read_only": False},
                                        headers={"set-cookie": "x=1; Path=/"})
    r = await client.get("/system/status")
    assert r.json() == {"read_only": False} and "set-cookie" not in r.headers


async def test_non_edge_bearer_forwarded_verbatim(client, cloud):
    route = cloud.post("/auth/totp/verify").respond(200, json={"ok": 1})
    await client.post("/auth/totp/verify", json={"code": "1"},
                      headers={"Authorization": "Bearer challenge-token"})
    assert route.calls[0].request.headers["authorization"] == "Bearer challenge-token"


async def test_duplicated_initiative_param_cannot_bypass_move_lock(app, client):
    key = "/kiosk/sync/assets?initiative_id=m-1&initiative_id=m-2"
    app.state.store.run("INSERT INTO cache VALUES (?, 200, '{}', 'now')", (key,))
    hdrs = make_session(app, kiosk_move={"initiative_id": "m-1", "name": "Move"})
    r = await client.get(key, headers=hdrs)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "move_locked"


async def test_online_no_cloud_session_cacheable_miss_is_403_hit_is_served(app, client, cloud):
    cloud.get("/system/status").respond(200, json={})
    await app.state.upstream.probe()
    hdrs = make_session(app)
    r = await client.get(ASSETS, headers=hdrs)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "cloud_sign_in_required"
    app.state.store.run("INSERT INTO cache VALUES (?, 200, '{}', 'now')", (ASSETS,))
    r = await client.get(ASSETS, headers=hdrs)
    assert r.status_code == 200 and r.headers["x-edge-cache"] == "hit"


async def test_sign_out_without_cloud_session_is_204_even_online(app, client, cloud):
    cloud.get("/system/status").respond(200, json={})
    await app.state.upstream.probe()
    r = await client.post("/kiosk/sign-out", json={"serial": "x"}, headers=make_session(app))
    assert r.status_code == 204


async def test_offline_no_cloud_session_cacheable_miss_is_503(app, client):
    r = await client.get(ASSETS, headers=make_session(app))
    assert r.status_code == 503 and r.json()["detail"]["code"] == "edge_offline"


async def test_rejected_cloud_refresh_is_403_cloud_sign_in_required(app, client, cloud):
    app.state.upstream.save_session("p-1", refresh_token="r1", access_token="a1", expires_in=-60)
    cloud.post("/auth/refresh").respond(401, json={"detail": {"code": "session_expired"}})
    r = await client.post("/kiosk/assets/a-1/rfid", json={}, headers=make_session(app))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "cloud_sign_in_required"


async def test_heartbeat_without_cloud_session_is_edge_offline_even_online(app, client, cloud):
    cloud.get("/system/status").respond(200, json={})
    beat = cloud.post("/kiosk/heartbeat").respond(200, json={"registration": "ok"})
    await app.state.upstream.probe()
    r = await client.post("/kiosk/heartbeat", json={"serial": "x"}, headers=make_session(app))
    assert r.status_code == 503 and r.json()["detail"]["code"] == "edge_offline"
    assert not beat.called


async def test_heartbeat_with_rejected_cloud_refresh_is_edge_offline(app, client, cloud):
    app.state.upstream.save_session("p-1", refresh_token="r1", access_token="a1", expires_in=-60)
    cloud.post("/auth/refresh").respond(401, json={"detail": {"code": "session_expired"}})
    r = await client.post("/kiosk/heartbeat", json={"serial": "x"}, headers=make_session(app))
    assert r.status_code == 503 and r.json()["detail"]["code"] == "edge_offline"


async def test_unhealthy_cloud_serves_cache(app, client, cloud):
    _online_as(app)
    cloud.get(ASSETS).respond(200, json={"assets": [1]})
    hdrs = make_session(app)
    await client.get(ASSETS, headers=hdrs)
    cloud.get(ASSETS).respond(504, text="Gateway Timeout")
    r = await client.get(ASSETS, headers=hdrs)
    assert r.status_code == 200 and r.headers["x-edge-cache"] == "hit"


async def test_heartbeat_clear_setup_drops_the_laptops_shared_setup(app, client, cloud):
    # Clear Setup from the portal: the browser drops its own setup, and the
    # edge must drop the shared copy too, or the shell would load it right back.
    from edge import laptop_setup
    _online_as(app)
    laptop_setup.save(app.state.store, {"initiative_id": "m-1", "initiative_name": "Move"}, "label")
    cloud.post("/kiosk/heartbeat").respond(200, json={"registration": "ok", "clear_setup": "c-1"})
    r = await client.post("/kiosk/heartbeat", headers=make_session(app), json={"serial": "x"})
    assert r.status_code == 200 and r.json()["clear_setup"] == "c-1"
    assert laptop_setup.load(app.state.store) is None


async def test_heartbeat_without_clear_setup_keeps_the_shared_setup(app, client, cloud):
    from edge import laptop_setup
    _online_as(app)
    laptop_setup.save(app.state.store, {"initiative_id": "m-1", "initiative_name": "Move"}, "label")
    cloud.post("/kiosk/heartbeat").respond(200, json={"registration": "ok", "clear_setup": None})
    await client.post("/kiosk/heartbeat", headers=make_session(app), json={"serial": "x"})
    assert laptop_setup.load(app.state.store)["initiative_name"] == "Move"


# ── the reader snapshot rides the station heartbeat, never the person one ──

FORGED = {"serial": "forged", "mac": "00:00:00:00:00:00", "reachable": True}


async def _heartbeat(app, client, cloud, **extra):
    _online_as(app)
    route = cloud.post("/kiosk/heartbeat").respond(200, json={"registration": "ok"})
    await client.post("/kiosk/heartbeat", headers=make_session(app),
                      json={"serial": "browser", "name": "Browser", "mode": "web", "version": "1",
                            **extra})
    return json.loads(route.calls[-1].request.content)


async def test_person_heartbeat_never_carries_reader(app, client, cloud):
    from edge.db import now_iso
    laptop_setup.save(app.state.store, {"initiative_id": "m-1"}, "rfid")
    app.state.reader_snapshot = {"serial": "22131010562035", "make": "Zebra",
                                 "reachable": True, "tags_24h": 3, "taken_at": now_iso()}
    sent = await _heartbeat(app, client, cloud)
    assert "reader" not in sent
    assert sent["serial"] == app.state.identity.serial and sent["mode"] == "laptop"
    sent = await _heartbeat(app, client, cloud, reader=FORGED)
    assert "reader" not in sent


async def test_heartbeat_clear_setup_clears_key(app, client, cloud):
    from edge import laptop_setup
    from edge.rfid import station_key
    _online_as(app)
    laptop_setup.save(app.state.store, {"initiative_id": "m-1"}, "rfid")
    station_key.store_key(app.state.store, app.state.keys, "the-station-key")
    cloud.post("/kiosk/heartbeat").respond(200, json={"registration": "ok", "clear_setup": "c-1"})
    r = await client.post("/kiosk/heartbeat", headers=make_session(app), json={"serial": "x"})
    assert r.status_code == 200
    assert station_key.load_key(app.state.store, app.state.keys) is None


async def test_heartbeat_without_clear_setup_keeps_key(app, client, cloud):
    from edge.rfid import station_key
    _online_as(app)
    station_key.store_key(app.state.store, app.state.keys, "the-station-key")
    cloud.post("/kiosk/heartbeat").respond(200, json={"registration": "ok", "clear_setup": None})
    await client.post("/kiosk/heartbeat", headers=make_session(app), json={"serial": "x"})
    assert station_key.load_key(app.state.store, app.state.keys) == "the-station-key"


async def test_browser_cannot_reach_station_key_routes(app, client, cloud):
    """The station key and the station routes are the edge's own business:
    a browser call never reaches the portal (it would hand the raw key to
    the browser and replace the laptop's stored one)."""
    _online_as(app)
    issue = cloud.post("/kiosk/station-key").respond(200, json={"key": "leaked"})
    station = cloud.route(url__regex=r".*/kiosk/station/.*").respond(200, json={})
    hdrs = make_session(app)
    r = await client.post("/kiosk/station-key", headers=hdrs, json={"serial": "x"})
    assert r.status_code == 404 and "leaked" not in r.text
    for method, path in (("GET", "/kiosk/station/sync/assets?serial=x&initiative_id=m-1"),
                         ("POST", "/kiosk/station/scans"),
                         ("GET", "/kiosk/station")):
        r = await client.request(method, path, headers=hdrs, json={} if method == "POST" else None)
        assert r.status_code == 404, path
    r = await client.post("/kiosk/station-key")  # anonymous too
    assert r.status_code == 404
    assert not issue.called and not station.called


async def test_repeated_slashes_cannot_reach_station_key_routes(app, client, cloud):
    _online_as(app)
    upstream = cloud.route(url__regex=r".*station.*").respond(200, json={"key": "leaked"})
    hdrs = make_session(app)
    for path in ("/kiosk//station-key", "//kiosk/station-key", "/kiosk///station/scans",
                 "/kiosk//station", "/kiosk/station//sync/assets"):
        r = await client.post(path, headers=hdrs, json={})
        assert r.status_code == 404, path
    assert not upstream.called


async def test_synced_label_templates_are_served_offline(app, client, cloud):
    """The set the sync stored is what a laptop browser reads with no internet,
    under the same key the kiosk's fetch uses."""
    _online_as(app)
    app.state.syncer.set_target("m-1", "p-1")
    key = "/kiosk/sync/label-templates?initiative_id=m-1"
    cloud.get(url__regex=r"/kiosk/sync/.*").respond(200, json={"templates": [{"id": "t-1"}]})
    cloud.get(url__regex=r"/kiosk/(setup-options|labels/vocab)").respond(200, json={})
    cloud.get(url__regex=r"/kiosk/edge/move-passwords.*").respond(200, json={"moves": []})
    assert (await app.state.syncer.run())["last_error"] is None
    cloud.get(url__regex=r"/kiosk/sync/.*").mock(side_effect=httpx.ConnectError("down"))
    hdrs = make_session(app, kiosk_move={"initiative_id": "m-1", "name": "Move"})
    r = await client.get(key, headers=hdrs)
    assert r.status_code == 200 and r.json() == {"templates": [{"id": "t-1"}]}
    assert r.headers["x-edge-cache"] == "hit"


SETUP_KEY = "/kiosk/setup-options?surface=kiosk_web"


async def test_developer_setup_options_not_cached(app, client, cloud):
    _online_as(app)
    old = json.dumps({"developer_only_included": False, "scan_types": ["a"]})
    app.state.store.run("INSERT INTO cache VALUES (?, 200, ?, 'then')", (SETUP_KEY, old))
    dev = {"developer_only_included": True, "scan_types": ["a", "dev-only"]}
    cloud.get("/kiosk/setup-options").respond(200, json=dev)
    r = await client.get(SETUP_KEY, headers=make_session(app))
    assert r.status_code == 200 and r.json() == dev
    row = app.state.store.one("SELECT body FROM cache WHERE key=?", (SETUP_KEY,))
    assert row["body"] == old


async def test_non_developer_setup_options_cached(app, client, cloud):
    _online_as(app)
    body = {"developer_only_included": False, "scan_types": ["a"]}
    cloud.get("/kiosk/setup-options").respond(200, json=body)
    r = await client.get(SETUP_KEY, headers=make_session(app))
    assert r.status_code == 200
    row = app.state.store.one("SELECT body FROM cache WHERE key=?", (SETUP_KEY,))
    assert json.loads(row["body"]) == body
