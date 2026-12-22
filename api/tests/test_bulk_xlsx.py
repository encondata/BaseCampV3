"""The shared xlsx builder (imports/bulk.py build_rows_xlsx): it takes linear
time, keeps formula-looking text as text, and the five exports run it off the
event loop."""
import io
import threading

import openpyxl
import pytest
from openpyxl.worksheet.worksheet import Worksheet

from serversherpa.db.models import Asset, Person, PersonRole, Truck
from serversherpa.imports import bulk
from tests.test_sites_api import make_login
from tests.test_team_bulk_service import assign, mk_job, mk_site, mk_worker

COLS = ["name", "city", "notes"]


@pytest.fixture
async def admin_hdrs(db, client):
    person = Person(first_name="Ada", last_name="Admin", email="ada@test.example.com")
    db.add(person)
    await db.flush()
    db.add(PersonRole(person_id=person.id, role="admin"))
    await db.commit()
    return await make_login(db, client, person, "ada@test.example.com")


def test_max_row_is_not_read_per_row(monkeypatch):
    # openpyxl works max_row and max_column out by walking every cell, so a
    # read per row makes the build quadratic
    reads = {"max_row": 0, "max_column": 0}

    def counting(name):
        original = getattr(Worksheet, name)

        def get(self):
            reads[name] += 1
            return original.fget(self)

        return property(get)

    for name in reads:
        monkeypatch.setattr(Worksheet, name, counting(name))
    rows = [{"name": f"n{i}", "city": "c", "notes": ""} for i in range(50)]
    bulk.build_rows_xlsx(rows, COLS, "S", [("T", ["a"])])
    assert reads["max_row"] <= 2
    assert reads["max_column"] <= 2


def test_formula_text_stays_text():
    link = '=HYPERLINK("http://example.com","x")'
    rows = [{"name": link, "city": None, "notes": 5},
            {"name": "plain", "city": "+1", "notes": "=1+1"}]
    data = bulk.build_rows_xlsx(rows, COLS, "S", [])
    ws = openpyxl.load_workbook(io.BytesIO(data))["S"]
    assert [(c.value, c.data_type) for c in ws[2]] == [(link, "s"), (None, "n"), (5, "n")]
    assert [(c.value, c.data_type) for c in ws[3]] == [
        ("plain", "s"), ("+1", "s"), ("=1+1", "s")]


def test_reference_sheet_formula_text_stays_text():
    # the Reference sheet lists names people typed (workers, sites, clients...)
    link = '=HYPERLINK("http://example.com","x")'
    keys = [link, "+1+1", "-2+3", "@SUM(A1)", "Ana Lopez"]
    data = bulk.build_rows_xlsx([], COLS, "S", [("=1+1", keys), ("Sites", ["=2+2"])])
    ws = openpyxl.load_workbook(io.BytesIO(data))["Reference"]
    assert [(c.value, c.data_type) for c in ws["A"]] == [
        ("=1+1", "s"), *((k, "s") for k in keys),
        (None, "n"),                                # the blank row between blocks
        ("Sites", "s"), ("=2+2", "s")]


@pytest.mark.parametrize("export", ["workers", "sites", "trucks", "assets", "team"])
async def test_exports_build_off_the_event_loop(export, client, db, admin_hdrs, monkeypatch):
    job = await mk_job(db)
    site = await mk_site(db, "DC East")
    worker = await mk_worker(db, "Ana", "Lopez")
    await assign(db, job, worker, site=site)
    db.add_all([Truck(name="Truck 1"), Asset(name="core-sw-01")])
    await db.commit()
    url, sheet, expected = {
        "workers": ("/workers/bulk-import/export", "Workers", "Lopez"),
        "sites": ("/sites/bulk-import/export", "Sites", "DC East"),
        "trucks": ("/trucks/bulk-import/export", "Trucks", "Truck 1"),
        "assets": ("/assets/bulk-update/export", "Assets", "core-sw-01"),
        "team": (f"/initiatives/{job.id}/people/bulk/export", "Team", "Ana Lopez"),
    }[export]
    threads = []
    build = bulk.build_rows_xlsx

    def recording(*args):
        threads.append(threading.current_thread())
        return build(*args)

    monkeypatch.setattr(bulk, "build_rows_xlsx", recording)
    resp = await client.get(f"{url}?format=xlsx", headers=admin_hdrs)
    assert resp.status_code == 200, resp.text
    assert len(threads) == 1
    assert threads[0] is not threading.main_thread()
    ws = openpyxl.load_workbook(io.BytesIO(resp.content))[sheet]
    assert expected in [c.value for row in ws.iter_rows() for c in row]
