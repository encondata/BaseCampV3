"""Import-job routes: creation, gating, lifecycle transitions, template."""

import json
import uuid

import pytest
from sqlalchemy import func, select

from serversherpa.db.models import (
    Client,
    ImportJob,
    Initiative,
    PermissionOverride,
    Person,
    PersonRole,
    Role,
    RolePermission,
)
from serversherpa.imports.parsing import (
    TEMPLATE_GUIDE,
    TEMPLATE_HEADERS,
    build_template_xlsx,
)
from serversherpa.services.storage import get_object

from .client_groups_fixtures import client_user
from .test_assets_api import login, make_login
from .test_initiative_assets_api import _move, _project, _view_only_headers

CSV = b"Serial Number,Asset Name\nSN-1,web-01\n"
RAW_CSV = b"Serial Number,IDRAC IP,MGMT 3\nSN-1,10.0.0.1,x\n"
FT = {
    "header_row": 3,
    "names": {"Destination Rack": "Future Rack", "Serial Number": None},
    "matches": {"columns": {"future rack": {"header": "Future Rack",
                                            "target": "destination_rack"},
                            "notes": {"header": "Notes", "target": None},
                            "console": {"header": "Console", "target": None, "stripped": True}},
                "last_targets": ["destination_rack"], "sheet": "Sheet1", "header_row": 3},
}


def _upload(client, headers, iid, content=CSV, filename="ft.csv", **form):
    data = {"make_model_mode": "fuzzy", "generate_serials": "false", **form}
    return client.post(f"/initiatives/{iid}/assets/import-jobs",
                       headers=headers, data=data,
                       files={"file": (filename, content, "text/csv")})


async def test_create_job_stores_file_and_queues(client, db, seeded_user):
    headers = await login(client)
    iid = await _move(client, headers)
    resp = await _upload(client, headers, iid,
                         make_model_mode="hybrid", generate_serials="true")
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["phase"] == "validate"
    assert body["status"] == "queued"
    assert body["filename"] == "ft.csv"
    assert body["options"] == {"make_model_mode": "hybrid",
                               "generate_serials": True}
    job = await db.get(ImportJob, uuid.UUID(body["id"]))
    assert job.kind == "move_assets"
    assert await get_object(job.file_key) == CSV

    status = await client.get(
        f"/initiatives/assets/import-jobs/{body['id']}", headers=headers)
    assert status.status_code == 200
    assert status.json()["id"] == body["id"]


async def test_create_job_validation_errors(client, db, seeded_user):
    headers = await login(client)
    pid = await _project(client, headers)
    resp = await _upload(client, headers, pid)
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "not_a_move"

    iid = await _move(client, headers)
    resp = await _upload(client, headers, iid, filename="ft.txt")
    assert resp.json()["detail"]["code"] == "unsupported_file"
    resp = await _upload(client, headers, iid, content=b"")
    assert resp.json()["detail"]["code"] == "empty_file"
    resp = await _upload(client, headers, iid, make_model_mode="yolo")
    assert resp.json()["detail"]["code"] == "invalid_make_model_mode"


@pytest.mark.parametrize("content,filename,detail", [
    (RAW_CSV, "raw.csv",
     {"code": "sensitive_columns", "columns": ["IDRAC IP", "MGMT 3"]}),
    (b"Client F-T\nSerial Number\nSN-1\n", "raw.csv", {"code": "missing_serial_column"}),
    (b"not really xlsx", "raw.xlsx", {"code": "invalid_xlsx"}),
])
async def test_a_raw_file_is_refused_before_it_is_stored(
        client, db, seeded_user, monkeypatch, content, filename, detail):
    headers = await login(client)
    iid = await _move(client, headers)
    stored = []

    async def put(*args):
        stored.append(args)

    monkeypatch.setattr("serversherpa.api.routes.initiatives.put_object", put)
    resp = await _upload(client, headers, iid, content=content, filename=filename)
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"] == detail
    assert stored == []
    assert await db.scalar(select(func.count()).select_from(ImportJob)) == 0


async def _ft_matches(client, headers, iid):
    resp = await client.get(f"/initiatives/{iid}/assets/ft-matches", headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_an_upload_saves_its_matches_on_the_move(client, db, seeded_user):
    headers = await login(client)
    iid = await _move(client, headers)
    move = await db.get(Initiative, uuid.UUID(iid))
    updated_at = move.updated_at
    assert await _ft_matches(client, headers, iid) is None

    resp = await _upload(client, headers, iid, ft=json.dumps(FT))
    assert resp.status_code == 201, resp.text
    assert resp.json()["options"] == {
        "make_model_mode": "fuzzy", "generate_serials": False,
        "header_row": 3, "ft_names": FT["names"]}
    saved = await _ft_matches(client, headers, iid)
    assert saved.pop("saved_at") and saved.pop("saved_by") == str(seeded_user.id)
    assert saved == FT["matches"]
    await db.refresh(move)
    assert move.updated_at == updated_at          # nothing about the move itself changed

    renamed = {**FT, "matches": {**FT["matches"], "columns": {
        "new rack": {"header": "New Rack", "target": "destination_rack"}}}}
    assert (await _upload(client, headers, iid, ft=json.dumps(renamed))).status_code == 201
    saved = await _ft_matches(client, headers, iid)
    assert {k: c["target"] for k, c in saved["columns"].items()} == {
        "new rack": "destination_rack", "notes": None, "console": None}
    assert saved["columns"]["console"] == FT["matches"]["columns"]["console"]


@pytest.mark.parametrize("form", [{}, {"ft": json.dumps({**FT, "matches": None})}])
async def test_an_upload_without_matches_leaves_the_saved_ones(client, db, seeded_user, form):
    headers = await login(client)
    iid = await _move(client, headers)
    await _upload(client, headers, iid, ft=json.dumps(FT))
    before = await _ft_matches(client, headers, iid)
    resp = await _upload(client, headers, iid, **form)
    assert resp.status_code == 201, resp.text
    assert ("header_row" in resp.json()["options"]) is bool(form)
    assert await _ft_matches(client, headers, iid) == before


@pytest.mark.parametrize("content,ft,detail", [
    (RAW_CSV, FT, {"code": "sensitive_columns", "columns": ["IDRAC IP", "MGMT 3"]}),
    (CSV, {**FT, "header_row": 0}, {"code": "invalid_ft"}),
    (CSV, {**FT, "cells": ["sw-core-01:eth1/1"]}, {"code": "invalid_ft"}),
])
async def test_a_refused_upload_saves_no_matches(
        client, db, seeded_user, monkeypatch, content, ft, detail):
    headers = await login(client)
    iid = await _move(client, headers)
    stored = []

    async def put(*args):
        stored.append(args)

    monkeypatch.setattr("serversherpa.api.routes.initiatives.put_object", put)
    resp = await _upload(client, headers, iid, content=content, ft=json.dumps(ft))
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"] == detail
    assert stored == []
    assert await db.scalar(select(func.count()).select_from(ImportJob)) == 0
    assert await _ft_matches(client, headers, iid) is None


async def test_matches_are_not_saved_when_the_file_cannot_be_stored(
        client, db, seeded_user, monkeypatch):
    headers = await login(client)
    iid = await _move(client, headers)

    async def put(*args):
        raise OSError("storage down")

    monkeypatch.setattr("serversherpa.api.routes.initiatives.put_object", put)
    with pytest.raises(OSError):
        await _upload(client, headers, iid, ft=json.dumps(FT))
    assert await _ft_matches(client, headers, iid) is None


async def test_reading_the_matches_is_gated_like_the_upload(client, db, seeded_user):
    headers = await login(client)
    iid = await _move(client, headers)
    url = f"/initiatives/{iid}/assets/ft-matches"
    viewer = await _view_only_headers(db, client)
    assert (await client.get(url, headers=viewer)).status_code == 403

    project = await client.get(
        f"/initiatives/{await _project(client, headers)}/assets/ft-matches", headers=headers)
    assert project.status_code == 422
    assert project.json()["detail"]["code"] == "not_a_move"
    missing = await client.get(f"/initiatives/{uuid.uuid4()}/assets/ft-matches", headers=headers)
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "initiative_not_found"

    # a client's own person, allowed to change initiatives: their move, still ours to import
    acme = Client(name="Acme")
    db.add(acme)
    await db.flush()
    (await db.get(Initiative, uuid.UUID(iid))).client_id = acme.id
    await db.commit()
    theirs = await client_user(db, client, acme.id, "client_owner")
    await _allow(db, "cg-user@test.example.com", "change")
    resp = await client.get(url, headers=theirs)
    assert resp.status_code == 403, resp.text


async def _allow(db, email: str, action: str) -> None:
    person = await db.scalar(select(Person).where(Person.email == email))
    db.add(PermissionOverride(person_id=person.id, resource="initiatives",
                              action=action, allow=True))
    await db.commit()


async def test_permission_gate(client, db, seeded_user):
    headers = await login(client)
    iid = await _move(client, headers)
    viewer = await _view_only_headers(db, client)
    resp = await _upload(client, viewer, iid)
    assert resp.status_code == 403
    resp = await client.get("/initiatives/assets/import-template",
                            headers=viewer)
    assert resp.status_code == 403
    resp = await client.get("/initiatives/assets/import-template?format=json",
                            headers=viewer)
    assert resp.status_code == 403


async def test_commit_requires_completed_validate(client, db, seeded_user):
    headers = await login(client)
    iid = await _move(client, headers)
    job_id = (await _upload(client, headers, iid)).json()["id"]

    resp = await client.post(
        f"/initiatives/assets/import-jobs/{job_id}/commit", headers=headers)
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "job_not_ready"

    job = await db.get(ImportJob, uuid.UUID(job_id))
    job.status = "completed"
    job.results = {"summary": {}, "details": []}
    job.processed_rows = 1
    await db.commit()

    resp = await client.post(
        f"/initiatives/assets/import-jobs/{job_id}/commit", headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["phase"] == "commit"
    assert body["status"] == "queued"
    assert body["processed_rows"] == 0
    assert body["results"] is None


async def test_commit_records_who_committed(client, db, seeded_user):
    """A uploads the file and B, another person who may change initiatives, presses Import: the
    job keeps both, because the worker tells the committer and the uploader how it ended. An
    upload alone has no committer."""
    alice = await login(client)
    iid = await _move(client, alice)
    job_id = (await _upload(client, alice, iid)).json()["id"]
    job = await db.get(ImportJob, uuid.UUID(job_id))
    assert (job.created_by, job.committed_by) == (seeded_user.id, None)
    job.status = "completed"
    job.results = {"summary": {}, "details": []}
    bob = Person(first_name="Bob", last_name="Builder", email="bob@test.example.com")
    db.add(bob)
    await db.flush()
    db.add(PersonRole(person_id=bob.id, role="staff"))
    await db.commit()
    bob_headers = await make_login(db, client, bob, "bob@test.example.com")

    resp = await client.post(
        f"/initiatives/assets/import-jobs/{job_id}/commit", headers=bob_headers)
    assert resp.status_code == 200, resp.text

    await db.refresh(job)
    assert (job.phase, job.status) == ("commit", "queued")
    assert (job.created_by, job.committed_by) == (seeded_user.id, bob.id)


async def test_cancel_lifecycle(client, db, seeded_user):
    headers = await login(client)
    iid = await _move(client, headers)
    job_id = (await _upload(client, headers, iid)).json()["id"]

    resp = await client.post(
        f"/initiatives/assets/import-jobs/{job_id}/cancel", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["status"] == "cancelled"   # queued -> cancelled directly

    resp = await client.post(
        f"/initiatives/assets/import-jobs/{job_id}/cancel", headers=headers)
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "job_already_finished"


async def test_job_not_found(client, seeded_user):
    headers = await login(client)
    resp = await client.get(
        f"/initiatives/assets/import-jobs/{uuid.uuid4()}", headers=headers)
    assert resp.status_code == 404
    assert resp.json()["detail"]["code"] == "import_job_not_found"


async def test_storage_key_never_embeds_the_uploaded_filename(
        client, db, seeded_user):
    """The object key is derived from the job id plus the (validated)
    extension — an attacker-chosen filename must not steer where the
    bytes land. The original name is kept on the job row for the worker
    and the UI."""
    headers = await login(client)
    iid = await _move(client, headers)
    resp = await _upload(client, headers, iid, filename="../../x.csv")
    assert resp.status_code == 201, resp.text
    job = await db.get(ImportJob, uuid.UUID(resp.json()["id"]))
    assert ".." not in job.file_key
    assert "x.csv" not in job.file_key
    assert job.file_key == f"import-jobs/{iid}/{job.id}/{job.id}.csv"
    assert job.filename == "../../x.csv"
    assert await get_object(job.file_key) == CSV

    resp = await _upload(client, headers, iid, filename="Roster.XLSX",
                         content=build_template_xlsx())
    job = await db.get(ImportJob, uuid.UUID(resp.json()["id"]))
    assert job.file_key.endswith(".xlsx")


async def test_template_downloads(client, seeded_user):
    headers = await login(client)
    resp = await client.get(
        "/initiatives/assets/import-template?format=csv", headers=headers)
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    assert resp.text.splitlines()[0].startswith("Serial Number,Asset Name")

    resp = await client.get(
        "/initiatives/assets/import-template?format=xlsx", headers=headers)
    assert resp.status_code == 200
    assert "spreadsheetml" in resp.headers["content-type"]

    resp = await client.get(
        "/initiatives/assets/import-template?format=pdf", headers=headers)
    assert resp.status_code == 422


@pytest.mark.parametrize("format", ["csv", "xlsx", "json"])
async def test_template_needs_only_add_or_change(client, db, format):
    """Create a move in steps asks for initiatives:add alone, and its match
    step can't run without the template's columns."""
    db.add(Role(name="move_starter", description="test-only", scope_anchor="global"))
    await db.flush()
    db.add(RolePermission(role="move_starter", resource="initiatives", action="add"))
    person = Person(first_name="Ann", last_name="Adder")
    db.add(person)
    await db.flush()
    db.add(PersonRole(person_id=person.id, role="move_starter"))
    await db.commit()
    adder = await make_login(db, client, person, "ann@test.example.com")
    url = f"/initiatives/assets/import-template?format={format}"
    resp = await client.get(url, headers=adder)
    assert resp.status_code == 200, resp.text

    acme = Client(name="Acme")
    db.add(acme)
    await db.commit()
    theirs = await client_user(db, client, acme.id, "client_owner")
    await _allow(db, "cg-user@test.example.com", "add")
    assert (await client.get(url, headers=theirs)).status_code == 403     # not global


async def test_template_columns_json(client, seeded_user):
    headers = await login(client)
    resp = await client.get(
        "/initiatives/assets/import-template?format=json", headers=headers)
    assert resp.status_code == 200
    cols = resp.json()["columns"]
    assert [c["header"] for c in cols] == TEMPLATE_HEADERS
    assert cols[0] == {
        "header": "Serial Number", "field": "serial_number",
        "aliases": ["serial number"], "required": True,
        "accepts": TEMPLATE_GUIDE["Serial Number"], "example": "SN-0001",
    }
    pod = next(c for c in cols if c["field"] == "source_pod")
    assert {"pod", "pod #", "source pod"} <= set(pod["aliases"])
    vendor = next(c for c in cols if c["field"] == "vendor_involvement")
    assert "vendor involvment" in vendor["aliases"]
    assert all(c["accepts"] for c in cols)
    assert sum(c["required"] for c in cols) == 1
