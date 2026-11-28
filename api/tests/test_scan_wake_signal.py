"""Every writer of `raw_scans` signals the matching worker on `ss_raw_scans`
(empty payload, on its own transaction, so the signal goes out only if the
scan commits). A guard fails the build if a new writer forgets to signal."""

import ast
import asyncio
import contextlib
import pathlib
import uuid

from sqlalchemy import select

from serversherpa.db.models import RawScan
from serversherpa.notifications import live
from serversherpa.scans import wake
from tests import test_kiosk_containers_api as containers
from tests import test_kiosk_rfid_enroll_api as enroll
from tests import test_kiosk_scans_api as scans_api
from tests import test_kiosk_station_scans as station
from tests import test_kiosk_trucks_api as trucks
from tests.test_sites_api import login


@contextlib.asynccontextmanager
async def _listening():
    """Yield (event, payloads): the event is set by each ss_raw_scans notification."""
    conn = await live.connect_raw("-test")
    event = asyncio.Event()
    payloads: list[str] = []

    def cb(_conn, _pid, _channel, payload):
        payloads.append(payload)
        event.set()

    await conn.add_listener(wake.CHANNEL, cb)
    try:
        yield event, payloads
    finally:
        await conn.close()


async def _arrived(event, timeout=5.0):
    await asyncio.wait_for(event.wait(), timeout)


async def _raw_count(db):
    db.expire_all()
    return len((await db.scalars(select(RawScan))).all())


def test_channel_name():
    assert wake.CHANNEL == "ss_raw_scans"


async def test_signal_is_delivered_on_commit_only(db):
    async with _listening() as (event, payloads):
        await wake.signal_raw_scans(db)
        await db.rollback()
        with contextlib.suppress(TimeoutError):
            await _arrived(event, 0.5)
        assert not event.is_set()

        await wake.signal_raw_scans(db)
        await db.commit()
        await _arrived(event)
        assert payloads == [""]


async def test_scan_batch_route_signals(client, db, seeded_user):
    hdrs = await login(client)
    await scans_api._seed_device(db)
    await db.commit()
    async with _listening() as (event, _):
        resp = await client.post("/kiosk/scans", headers=hdrs, json={
            "serial": scans_api.SERIAL, "scans": [scans_api._scan("EPC-WAKE-1")]})
        assert resp.status_code == 200, resp.text
        assert len(resp.json()["accepted"]) == 1
        assert await _raw_count(db) == 1
        await _arrived(event)


async def test_empty_scan_batch_does_not_signal(client, db, seeded_user):
    hdrs = await login(client)
    await scans_api._seed_device(db)
    await db.commit()
    async with _listening() as (event, _):
        resp = await client.post("/kiosk/scans", headers=hdrs, json={
            "serial": scans_api.SERIAL, "scans": [scans_api._scan("EPC-WAKE-BAD", site_id=str(uuid.uuid4()))]})
        assert resp.status_code == 200, resp.text
        assert resp.json()["accepted"] == [] and len(resp.json()["rejected"]) == 1
        assert await _raw_count(db) == 0
        with contextlib.suppress(TimeoutError):
            await _arrived(event, 0.5)
        assert not event.is_set()


async def test_station_scan_route_signals(client, db, seeded_user):
    _device, _init, key = await station._station(db)
    async with _listening() as (event, _):
        resp = await station._post(client, key, [station._scan("EPC-WAKE-ST")])
        assert resp.status_code == 200, resp.text
        assert len(await station._rows(db, "EPC-WAKE-ST")) == 1
        await _arrived(event)


async def test_rfid_enroll_route_signals(client, db, seeded_user):
    hdrs = await login(client)
    *_, asset = await enroll._seed(db)
    await db.commit()
    asset_id = asset.id
    async with _listening() as (event, _):
        resp = await enroll._post(client, hdrs, asset_id, tag="100348")
        assert resp.status_code == 200, resp.text
        assert await _raw_count(db) == 1
        await _arrived(event)


async def test_container_pack_route_signals(client, db, seeded_user):
    hdrs = await login(client)
    _site, _init, _cp, _device, crate, _other, asset = await containers._seed(db)
    await db.commit()
    crate_id, asset_id = crate.id, asset.id
    async with _listening() as (event, _):
        resp = await containers._post(client, hdrs, crate_id, asset_id)
        assert resp.status_code == 200, resp.text
        assert await _raw_count(db) == 1
        await _arrived(event)


async def test_truck_load_route_signals(client, db, seeded_user):
    hdrs = await login(client)
    _site, _dest, _init, _cp, _device, truck, _other, crate, *_ = await trucks._seed(db)
    await db.commit()
    truck_id, crate_id = truck.id, crate.id
    async with _listening() as (event, _):
        resp = await trucks._post(client, hdrs, truck_id, crate_id)
        assert resp.status_code == 200, resp.text
        assert await _raw_count(db) == 1
        await _arrived(event)


# ── guard: a new raw_scans writer must signal ────────────────────────

def _call_name(node: ast.Call) -> str | None:
    f = node.func
    if isinstance(f, ast.Name):
        return f.id
    if isinstance(f, ast.Attribute):
        return f.attr
    return None


def _writers_missing_signal(source: str) -> tuple[list[str], list[str]]:
    """-> (writers, writers_that_do_not_signal): functions that insert or
    construct a RawScan, and which of them never call signal_raw_scans."""
    writers, unsignaled = [], []
    for fn in ast.walk(ast.parse(source)):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        writes = signals = False
        for node in ast.walk(fn):
            if not isinstance(node, ast.Call):
                continue
            name = _call_name(node)
            if name == "RawScan" or (name in ("pg_insert", "insert") and any(
                    isinstance(a, ast.Name) and a.id == "RawScan" for a in node.args)):
                writes = True
            elif name == "signal_raw_scans":
                signals = True
        if writes:
            writers.append(fn.name)
            if not signals:
                unsignaled.append(fn.name)
    return writers, unsignaled


def test_every_raw_scan_writer_signals():
    root = pathlib.Path(wake.__file__).resolve().parents[1]
    writers, unsignaled = [], []
    for path in sorted(root.rglob("*.py")):
        w, u = _writers_missing_signal(path.read_text())
        writers += [f"{path.name}:{n}" for n in w]
        unsignaled += [f"{path.name}:{n}" for n in u]
    assert len(writers) >= 4, writers
    assert not unsignaled, f"raw_scans writers that never call signal_raw_scans: {unsignaled}"


def test_the_guard_bites():
    src = (
        "async def quiet(db):\n"
        "    await db.execute(pg_insert(RawScan).values({}))\n"
        "async def loud(db):\n"
        "    db.add(RawScan(scanned_value='x'))\n"
        "    await signal_raw_scans(db)\n"
        "def other(db):\n"
        "    return 1\n")
    writers, unsignaled = _writers_missing_signal(src)
    assert writers == ["quiet", "loud"]
    assert unsignaled == ["quiet"]
