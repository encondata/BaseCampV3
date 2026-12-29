"""The server-side refusal of a client's raw From-To file, before it is stored."""

import io
import json
from pathlib import Path

import openpyxl
import openpyxl.styles
import pytest

from serversherpa.imports.parsing import ImportFileError, build_template_csv, build_template_xlsx
from serversherpa.imports.sensitive import sensitive_kind
from serversherpa.imports.upload_check import check_upload

# shared with the portal's own check, so the two rules cannot drift
CASES = json.loads((Path(__file__).resolve().parents[2]
                    / "portal/src/lib/fixtures/sensitiveHeaders.json").read_text())


def xlsx(*sheets, titles=()) -> bytes:
    """A workbook with one sheet per list of rows."""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for i, rows in enumerate(sheets):
        ws = wb.create_sheet(titles[i] if i < len(titles) else f"Sheet{i + 1}")
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def refusal(filename: str, content: bytes) -> ImportFileError:
    with pytest.raises(ImportFileError) as e:
        check_upload(filename, content)
    return e.value


@pytest.mark.parametrize("case", CASES, ids=[c["header"] for c in CASES])
def test_sensitive_kind_matches_the_shared_cases(case):
    assert sensitive_kind(case["header"]) == case["kind"]


def test_refuses_a_sensitive_column_by_name():
    e = refusal("a.xlsx", xlsx([["Serial Number", "IDRAC IP", "MGMT 3"], ["S1", "10.0.0.1", "x"]]))
    assert e.code == "sensitive_columns"
    assert e.extra == {"columns": ["IDRAC IP", "MGMT 3"]}


def test_refuses_a_sensitive_column_in_a_csv():
    e = refusal("a.CSV", b"\xef\xbb\xbfSerial Number, DATA 7 ,Owner\nS1,sw1:eth1,me\n")
    assert (e.code, e.extra) == ("sensitive_columns", {"columns": ["DATA 7"]})


def test_our_own_template_passes():
    check_upload("t.xlsx", build_template_xlsx())
    check_upload("t.csv", build_template_csv().encode())


def test_our_columns_and_other_unknown_columns_pass():
    headers = ["serial number", "Data 1", "Mgmt 2", "Warranty", "Data Center"]
    check_upload("a.xlsx", xlsx([headers, ["S1"]]))
    check_upload("a.csv", (",".join(headers) + "\nS1\n").encode())


@pytest.mark.parametrize("filename,content", [
    ("a.xlsx", xlsx([["Client From-To", "10.0.0.1"], ["Serial Number"], ["S1"]])),
    ("a.csv", b"Client From-To\nSerial Number\nS1\n"),
])
def test_a_title_row_above_the_headers_is_refused(filename, content):
    e = refusal(filename, content)
    assert (e.code, e.extra) == ("missing_serial_column", {})


def test_a_second_sheet_with_data_is_refused():
    head = [["Serial Number"], ["S1"]]
    assert refusal("a.xlsx", xlsx(head, [[], [None, "10.0.0.1"]])).code == "several_sheets"


def test_empty_and_reference_sheets_are_ignored():
    head = [["Serial Number"], ["S1"]]
    check_upload("a.xlsx", xlsx(head, [], [["Required column"]], titles=("From-To", "Empty", "Reference")))


def test_a_first_sheet_titled_reference_is_still_checked():
    content = xlsx([["Serial Number", "IP"]], titles=("Reference",))
    assert refusal("a.xlsx", content).code == "sensitive_columns"


@pytest.mark.parametrize("filename,content,code", [
    ("a.csv", b"\xff\xfe\x00\x81", "invalid_csv"),
    ("a.csv", b"x" * 200_000, "invalid_csv"),
    ("a.xlsx", b"not really xlsx", "invalid_xlsx"),
    ("a.xlsx", xlsx([]), "invalid_xlsx"),
])
def test_unreadable_files_are_refused(filename, content, code):
    assert refusal(filename, content).code == code


@pytest.mark.parametrize("header_line", [
    "Serial Number,Asset Name,",            # trailing comma
    "Serial Number,,Asset Name",            # blank header mid-row
    "#,Serial Number,---,\u540d\u79f0",       # nothing in a-z or 0-9
])
def test_blank_and_symbol_headers_pass(header_line):
    check_upload("a.csv", f"{header_line}\nS1,x,y,z\n".encode())


def test_a_styled_blank_header_cell_passes():
    wb = openpyxl.Workbook()
    wb.active.append(["Serial Number", None, "Asset Name"])
    wb.active["D1"].font = openpyxl.styles.Font(bold=True)
    buf = io.BytesIO()
    wb.save(buf)
    check_upload("a.xlsx", buf.getvalue())


def test_a_clients_own_reference_sheet_is_refused():
    content = xlsx([["Serial Number"], ["S1"]], [["Host", "IDRAC IP"], ["web-01", "10.0.0.1"]],
                   titles=("From-To", "Reference"))
    assert refusal("a.xlsx", content).code == "several_sheets"


def test_our_reference_sheet_with_an_extra_cell_is_refused():
    wb = openpyxl.load_workbook(io.BytesIO(build_template_xlsx()))
    wb["Reference"]["B2"] = "10.0.0.1"
    buf = io.BytesIO()
    wb.save(buf)
    assert refusal("t.xlsx", buf.getvalue()).code == "several_sheets"
