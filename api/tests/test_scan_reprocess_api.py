"""Reprocess scans API: moves with eligible scans, create (queued), poll, and the
one-job-at-a-time rule. Developer (`devtools`) only."""

import uuid

from sqlalchemy import select

from serversherpa.db.models import Initiative, ScanReprocessJob
from tests.test_matching_versions_api import dev
from tests.test_scan_reprocess import A, B, _scan, _scene
from tests.test_devtools import login as devtools_login

URL = "/devtools/scan-reprocess"


def _code(r):
    return r.json()["detail"]["code"]


async def _post(client, h, move, mode="dry_run"):
    return await client.post(URL, headers=h, json={"initiative_id": str(move.id), "mode": mode})


async def test_non_developer_gets_403_everywhere(client, db, seeded_user):
    h = await dev(client, db, seeded_user, role="admin")
    mid = str(uuid.uuid4())
    assert (await client.get(f"{URL}/moves", headers=h)).status_code == 403
    assert (await client.post(URL, headers=h, json={
        "initiative_id": mid, "mode": "apply"})).status_code == 403
    assert (await client.get(f"{URL}/{mid}", headers=h)).status_code == 403
    assert (await client.get(f"{URL}?initiative_id={mid}", headers=h)).status_code == 403


async def test_create_returns_queued_job(client, db, seeded_user):
    h = await dev(client, db, seeded_user)
    move, _ = await _scene(db)
    await db.commit()
    r = await _post(client, h, move, "apply")
    assert r.status_code == 202, r.text
    body = r.json()
    assert set(body) == {
        "id", "initiative_id", "initiative_name", "mode", "status", "scans_total",
        "scans_done", "results", "error", "created_by_name", "created_at",
        "started_at", "finished_at"}
    assert (body["status"], body["mode"], body["initiative_name"]) == ("queued", "apply", "Move M")
    assert body["scans_done"] == 0 and body["results"] is None
    job = await db.get(ScanReprocessJob, uuid.UUID(body["id"]))
    assert job.created_by == seeded_user.id
    assert body["created_by_name"] == seeded_user.display_name


async def test_create_unknown_move_404(client, db, seeded_user):
    h = await dev(client, db, seeded_user)
    r = await client.post(URL, headers=h, json={
        "initiative_id": str(uuid.uuid4()), "mode": "dry_run"})
    assert (r.status_code, _code(r)) == (404, "initiative_not_found")


async def test_second_job_while_active_is_409(client, db, seeded_user):
    h = await dev(client, db, seeded_user)
    move, _ = await _scene(db)
    await db.commit()
    first = await _post(client, h, move)
    assert first.status_code == 202
    r = await _post(client, h, move, "apply")
    assert (r.status_code, _code(r)) == (409, "reprocess_in_progress")
    # running blocks too; a finished job does not
    job = await db.get(ScanReprocessJob, uuid.UUID(first.json()["id"]))
    job.status = "running"
    await db.commit()
    assert (await _post(client, h, move)).status_code == 409
    job.status = "done"
    await db.commit()
    assert (await _post(client, h, move)).status_code == 202


async def test_get_job_and_missing(client, db, seeded_user):
    h = await dev(client, db, seeded_user)
    move, _ = await _scene(db)
    await db.commit()
    jid = (await _post(client, h, move)).json()["id"]
    r = await client.get(f"{URL}/{jid}", headers=h)
    assert r.status_code == 200 and r.json()["id"] == jid
    r = await client.get(f"{URL}/{uuid.uuid4()}", headers=h)
    assert (r.status_code, _code(r)) == (404, "job_not_found")


async def test_latest_job_lookup(client, db, seeded_user):
    h = await dev(client, db, seeded_user)
    move, _ = await _scene(db)
    await db.commit()
    r = await client.get(f"{URL}?initiative_id={move.id}", headers=h)
    assert r.status_code == 200 and r.json() is None
    first = (await _post(client, h, move)).json()["id"]
    job = await db.get(ScanReprocessJob, uuid.UUID(first))
    job.status = "done"
    await db.commit()
    second = (await _post(client, h, move, "apply")).json()["id"]
    r = await client.get(f"{URL}?initiative_id={move.id}", headers=h)
    assert r.json()["id"] == second


async def test_moves_count_only_eligible_scans(client, db, seeded_user):
    h = await dev(client, db, seeded_user)
    move, [a1, a2] = await _scene(db)
    other = Initiative(name="Quiet move", initiative_type="move", status="in_progress")
    old = Initiative(name="Old move", initiative_type="move", status="in_progress")
    gone = Initiative(name="Archived move", initiative_type="move", status="in_progress")
    db.add_all([other, old, gone])
    await db.flush()
    db.add_all([
        _scan(a1, move, A, 30, raw_id=1), _scan(a1, move, B, 20, raw_id=2),
        _scan(a2, move, A, 10, raw_id=3),
        _scan(a1, move, B, 5, raw_id=4, off_move=True),      # off-move: not eligible
        _scan(a1, move, A, 3, raw_id=None),                  # hand edit: not eligible
        _scan(a1, old, A, 60 * 25, raw_id=5),                # older than 24 h
        _scan(a1, gone, A, 10, raw_id=6),
    ])
    from datetime import UTC, datetime
    gone.archived_at = datetime.now(UTC)
    await db.commit()
    r = await client.get(f"{URL}/moves", headers=h)
    assert r.status_code == 200, r.text
    assert r.json() == [{"initiative_id": str(move.id), "name": "Move M",
                         "status": "in_progress", "scans": 3}]
