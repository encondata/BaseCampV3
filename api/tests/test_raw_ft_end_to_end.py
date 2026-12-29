"""A client's raw From-To (F-T) from the browser into the move: what the portal
really sends for one goes through the upload, the check and the import.

The portal's own code wrote the files in fixtures/ and fails its test when it
would send something else (portal/src/lib/ftConvert.fixture.test.ts, which has
the client's list as it was, and how to write them again). Version 2 is the
same list with a new rack for db-01, matched by what version 1 left on the move."""

import io
import json
import uuid
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select, text

from serversherpa.db.engine import get_sessionmaker
from serversherpa.db.models import Asset, AssetModel, ImportJob, InitiativeAsset
from serversherpa.imports.worker import run_once
from serversherpa.services.storage import get_object

from .test_assets_api import login
from .test_initiative_assets_api import _move

FIXTURES = Path(__file__).parent / "fixtures"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# The assets by serial as the importer saves it: the row in the client's own
# file, whose header is on row 3 and which has a blank row 5, and what is saved.
ASSETS = {
    "ex-7001": (4, {"name": "db-01", "source_rack": "A01", "source_ru": 12,
                    "destination_rack": "F11", "destination_ru": 20, "owner": "Database Team"}),
    "ex-7002": (6, {"name": "web-01", "source_rack": "A01", "source_ru": 3.5,
                    "destination_rack": "F11", "destination_ru": 22, "owner": "Web Team"}),
    "700123456789": (7, {"name": "web-02", "source_rack": "A02", "source_ru": 8,
                         "destination_rack": "F11", "destination_ru": 24, "owner": "Web Team"}),
}
RAW_FT = {
    "ex-7001": {
        "Hostname": "db-01", "Serial Number": "EX-7001", "Make": "Dell",
        "Model": "PowerEdge R640", "Current Rack": "A01", "Current RU": "12",
        "Future Rack": "F11", "Future RU": "20", "DCIM/Ownership": "Database Team",
        "Notes": "Two power cords"},
    "ex-7002": {
        "Hostname": "web-01", "Serial Number": "EX-7002", "Make": "Dell",
        "Model": "PowerEdge R640", "Current Rack": "A01", "Current RU": "3.5",
        "Future Rack": "F11", "Future RU": "22", "DCIM/Ownership": "Web Team", "Notes": ""},
    "700123456789": {
        "Hostname": "web-02", "Serial Number": "700123456789", "Make": "Dell",
        "Model": "PowerEdge R640", "Current Rack": "A02", "Current RU": "8",
        "Future Rack": "F11", "Future RU": "24", "DCIM/Ownership": "Web Team",
        "Notes": "Keep the rails"},
}
NO_RECORD = (None, False, None)


def _sent(name: str) -> tuple[bytes, dict]:
    """(the uploaded file, its `ft` and the values that were held back)."""
    return ((FIXTURES / f"{name}.xlsx").read_bytes(),
            json.loads((FIXTURES / f"{name}.json").read_text()))


async def _start(client, db) -> tuple[dict, str]:
    """A signed-in person's move, with the servers' model in the catalog."""
    db.add(AssetModel(make="Dell", model="PowerEdge R640"))
    await db.commit()
    headers = await login(client)
    return headers, await _move(client, headers)


async def _run(client, headers, job_id: str) -> list[tuple[int, str, str, str]]:
    """Let the worker take the queued job: each row it reports."""
    assert await run_once(get_sessionmaker()) is True
    job = (await client.get(f"/initiatives/assets/import-jobs/{job_id}", headers=headers)).json()
    assert (job["status"], job["error"]) == ("completed", None)
    return [(d["row"], d["serial_number"], d["status"], d["message"])
            for d in job["results"]["details"]]


async def _import(client, headers, move_id: str, name: str) -> tuple[str, list]:
    """Upload a version the way the page does, and import it once it is
    checked: the job's id, and its rows, which the check and the import agree on."""
    content, sent = _sent(name)
    resp = await client.post(
        f"/initiatives/{move_id}/assets/import-jobs", headers=headers,
        data={"make_model_mode": "fuzzy", "generate_serials": "false",
              "ft": json.dumps(sent["ft"])},
        files={"file": ("Example Corp F-T.xlsx", content, XLSX)})
    assert resp.status_code == 201, resp.text
    job_id = resp.json()["id"]
    checked = await _run(client, headers, job_id)

    resp = await client.post(f"/initiatives/assets/import-jobs/{job_id}/commit", headers=headers)
    assert resp.status_code == 200, resp.text
    assert await _run(client, headers, job_id) == checked
    return job_id, checked


async def _roster(move_id: str) -> dict[str, tuple[InitiativeAsset, Asset]]:
    async with get_sessionmaker()() as db:
        return {asset.serial_number: (row, asset) for row, asset in await db.execute(
            select(InitiativeAsset, Asset).join(Asset, Asset.id == InitiativeAsset.asset_id)
            .where(InitiativeAsset.initiative_id == uuid.UUID(move_id)))}


async def _matches(client, headers, move_id: str) -> dict:
    """What the move remembers, as the page reads it, without who and when."""
    saved = (await client.get(f"/initiatives/{move_id}/assets/ft-matches", headers=headers)).json()
    return {k: v for k, v in saved.items() if k not in ("saved_at", "saved_by")}


async def _everything_kept(job_id: str) -> str:
    """The stored file, every part of it unzipped, and every column of every
    row that the upload, the check and the import write, as one text."""
    async with get_sessionmaker()() as db:
        content = await get_object((await db.get(ImportJob, uuid.UUID(job_id))).file_key)
        rows = [row for table in ("import_jobs", "initiatives", "initiative_assets",
                                  "assets", "audit_log")
                for row in await db.scalars(text(f"SELECT row_to_json(t)::text FROM {table} t"))]
    with zipfile.ZipFile(io.BytesIO(content)) as xlsx:
        parts = [xlsx.read(part).decode() for part in xlsx.namelist()]
    # the search finds what was kept, in both: the client's Notes
    assert any("Two power cords" in part for part in parts)
    assert any("Two power cords" in row for row in rows)
    return "\n".join([*parts, *rows])


async def _assert_held_back(name: str, job_id: str) -> None:
    held_back = _sent(name)[1]["held_back"]
    assert len(held_back) == 9                   # three columns of three assets
    kept = await _everything_kept(job_id)
    assert [value for value in held_back if value in kept] == []


async def test_a_raw_ft_is_imported_without_its_data_mgmt_and_ip_columns(client, db, seeded_user):
    headers, move_id = await _start(client, db)
    job_id, rows = await _import(client, headers, move_id, "raw_ft_cleaned")

    assert rows == [(row, serial, "created", "Asset added to move")
                    for serial, (row, _) in ASSETS.items()]
    roster = await _roster(move_id)
    model_id = await db.scalar(select(AssetModel.id))
    assert {serial: {"name": asset.name, **{c: getattr(row, c) for c in (
                "source_rack", "source_ru", "destination_rack", "destination_ru", "owner")}}
            for serial, (row, asset) in roster.items()} == {
        serial: values for serial, (_, values) in ASSETS.items()}
    assert {serial: row.raw_ft for serial, (row, _) in roster.items()} == RAW_FT
    for row, asset in roster.values():
        assert asset.model_id == model_id
        assert (row.status, row.cable_info) == ("loaded_in_system", None)
        assert (row.ft_updated_at, row.ft_location_changed, row.ft_changes) == NO_RECORD

    _, sent = _sent("raw_ft_cleaned")
    assert await _matches(client, headers, move_id) == sent["ft"]["matches"]
    await _assert_held_back("raw_ft_cleaned", job_id)


async def test_the_next_version_moves_an_asset_that_is_on_a_truck(client, db, seeded_user):
    headers, move_id = await _start(client, db)
    await _import(client, headers, move_id, "raw_ft_cleaned")
    scanned = datetime(2026, 1, 5, 9, 30, tzinfo=UTC)
    on_truck = await db.get(InitiativeAsset, (await _roster(move_id))["ex-7001"][0].id)
    on_truck.status, on_truck.status_at = "on_truck", scanned
    await db.commit()

    start = datetime.now(UTC)
    job_id, rows = await _import(client, headers, move_id, "raw_ft_cleaned_v2")

    assert rows == [
        (4, "ex-7001", "updated", "Asset updated in move. Destination Rack: F11 → F12"),
        (6, "ex-7002", "unchanged", "No changes"),
        (7, "700123456789", "unchanged", "No changes")]
    roster = await _roster(move_id)
    row, _ = roster.pop("ex-7001")
    assert (row.status, row.status_at) == ("on_truck", scanned)
    assert row.destination_rack == "F12"
    assert row.raw_ft == {**RAW_FT["ex-7001"], "Future Rack": "F12"}
    assert start <= row.ft_updated_at <= datetime.now(UTC)
    assert row.ft_location_changed is True
    assert row.ft_changes == {"job_id": job_id, "status": "on_truck", "fields": {
        "destination_rack": {"from": "F11", "to": "F12"}}}
    for serial, (row, _) in roster.items():
        assert (row.status, row.destination_rack) == ("loaded_in_system", "F11")
        assert (row.ft_updated_at, row.ft_location_changed, row.ft_changes) == NO_RECORD
        assert row.raw_ft == RAW_FT[serial]

    _, sent = _sent("raw_ft_cleaned_v2")
    assert await _matches(client, headers, move_id) == sent["ft"]["matches"]
    await _assert_held_back("raw_ft_cleaned_v2", job_id)
