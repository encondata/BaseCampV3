"""Move-asset import file parsing: CSV/XLSX bytes -> numbered rows.

Headers are V2's upload-ft template verbatim (case-insensitive, including
v2's 'Vendor Involvment' misspelling) so existing facility-tracker
spreadsheets keep working. Unknown columns are NOT errors — they ride
along in the per-row `raw` dict and land in initiative_assets.raw_ft.
"""

import csv
import io
from typing import Any

MAX_BYTES = 20 * 1024 * 1024

CANONICAL = [
    "serial_number", "asset_name", "asset_make", "asset_model", "rfid_tag",
    "priority", "disposition", "owner",
    "source_pod", "source_rack", "source_ru", "source_position",
    "destination_pod", "destination_rack", "destination_ru",
    "destination_position",
    "data_1", "data_2", "data_3", "data_4", "data_5", "data_6",
    "mgmt_1", "mgmt_2", "vendor_involvement",
]

HEADER_MAP = {
    "serial number": "serial_number", "asset name": "asset_name",
    "asset make": "asset_make", "asset model": "asset_model",
    "rfid tag": "rfid_tag", "priority": "priority",
    "disposition": "disposition", "owner": "owner",
    # a sheet with one pod column is saying where the gear is today
    "pod": "source_pod", "pod #": "source_pod", "pod number": "source_pod",
    "source pod": "source_pod", "source pod #": "source_pod",
    "source pod number": "source_pod",
    "source rack": "source_rack", "source ru": "source_ru",
    "source position": "source_position",
    "destination pod": "destination_pod",
    "destination pod #": "destination_pod",
    "destination pod number": "destination_pod",
    "destination rack": "destination_rack",
    "destination ru": "destination_ru",
    "destination position": "destination_position",
    "data 1": "data_1", "data 2": "data_2", "data 3": "data_3",
    "data 4": "data_4", "data 5": "data_5", "data 6": "data_6",
    "mgmt 1": "mgmt_1", "mgmt 2": "mgmt_2",
    "vendor involvement": "vendor_involvement",
    "vendor involvment": "vendor_involvement",   # v2 template's spelling
}

TEMPLATE_HEADERS = [
    "Serial Number", "Asset Name", "Asset Make", "Asset Model", "RFID Tag",
    "Priority", "Disposition", "Owner", "Source Pod", "Source Rack",
    "Source RU", "Source Position", "Destination Pod", "Destination Rack",
    "Destination RU", "Destination Position", "Data 1", "Data 2", "Data 3",
    "Data 4", "Data 5", "Data 6", "Mgmt 1", "Mgmt 2", "Vendor Involvement",
]

SAMPLE_ROWS: list[dict] = [
    {"Serial Number": "SN-0001", "Asset Name": "web-01", "Asset Make": "Dell",
     "Asset Model": "PowerEdge R740", "RFID Tag": "", "Priority": "Wave 1",
     "Disposition": "Relocate", "Owner": "Platform",
     "Source Pod": "14", "Source Rack": "11.01.01.01A.02", "Source RU": "12",
     "Source Position": "Front",
     "Destination Pod": "9", "Destination Rack": "BJ08",
     "Destination RU": "24", "Destination Position": "Rear",
     "Data 1": "sw1:eth1/1", "Data 2": "", "Data 3": "", "Data 4": "",
     "Data 5": "", "Data 6": "", "Mgmt 1": "mgmt-sw:1", "Mgmt 2": "",
     "Vendor Involvement": ""},
    {"Serial Number": "SN-0002", "Asset Name": "san-01", "Asset Make": "HPE",
     "Asset Model": "Nimble HF20", "RFID Tag": "", "Priority": "Wave 2",
     "Disposition": "", "Owner": "", "Source Pod": "", "Source Rack": "BJ01",
     "Source RU": "3.5", "Source Position": "",
     "Destination Pod": "", "Destination Rack": "", "Destination RU": "",
     "Destination Position": "",
     "Data 1": "", "Data 2": "", "Data 3": "", "Data 4": "", "Data 5": "",
     "Data 6": "", "Mgmt 1": "", "Mgmt 2": "", "Vendor Involvement": "yes"},
]

# The second sheet of our xlsx template, one cell per row. The upload check
# leaves a sheet of this name alone only while it holds nothing but this text.
REFERENCE_SHEET = "Reference"
REFERENCE_LINES = [
    "Required column",
    "Serial Number (or enable serial generation with a non-blank Asset Name)",
    "",
    "Make/model modes",
    "fuzzy — match catalog + aliases; unmatched rows need review",
    "force — always create missing make/models",
    "hybrid — match first, create when unmatched",
]

# One line per template column for the Bulk Actions "Convert Raw F-T"
# column guide (served by import-template?format=json).
TEMPLATE_GUIDE: dict[str, str] = {
    "Serial Number": "The asset's serial number. Required unless Generate serials is on when you import.",
    "Asset Name": "Hostname or label, free text.",
    "Asset Make": "Manufacturer, matched against the make and model catalog.",
    "Asset Model": "Model, matched against the make and model catalog.",
    "RFID Tag": "The RFID tag (EPC) on the asset, if it has one.",
    "Priority": "Move wave or priority, free text.",
    "Disposition": "What happens to the asset (for example Relocate), free text.",
    "Owner": "The team or customer that owns the asset, free text.",
    "Source Pod": "Pod number where the asset is today.",
    "Source Rack": "Rack the asset sits in today.",
    "Source RU": "Rack unit today; halves like 3.5 are allowed.",
    "Source Position": "Front or Rear today.",
    "Destination Pod": "Pod number the asset moves to.",
    "Destination Rack": "Rack the asset moves to.",
    "Destination RU": "Rack unit it moves to; halves like 3.5 are allowed.",
    "Destination Position": "Front or Rear after the move.",
    "Data 1": "Data cable connection (for example a switch port), free text.",
    "Data 2": "Data cable connection, free text.",
    "Data 3": "Data cable connection, free text.",
    "Data 4": "Data cable connection, free text.",
    "Data 5": "Data cable connection, free text.",
    "Data 6": "Data cable connection, free text.",
    "Mgmt 1": "Management cable connection, free text.",
    "Mgmt 2": "Management cable connection, free text.",
    "Vendor Involvement": "yes or no: whether a vendor is involved with this asset.",
}


def template_columns() -> list[dict]:
    """The From-To template's columns in order, with the header aliases the
    import accepts for each, for tools that map other spreadsheets onto it."""
    out: list[dict] = []
    for header, field in zip(TEMPLATE_HEADERS, CANONICAL, strict=True):
        out.append({
            "header": header,
            "field": field,
            "aliases": sorted(k for k, v in HEADER_MAP.items() if v == field),
            "required": field == "serial_number",
            "accepts": TEMPLATE_GUIDE[header],
            "example": SAMPLE_ROWS[0][header],
        })
    return out


class ImportFileError(Exception):
    """Whole-file failure (not a per-row error)."""

    def __init__(self, code: str, **extra: Any) -> None:
        super().__init__(code)
        self.code = code
        self.extra = extra


def cell_text(value: Any) -> str:
    """Spreadsheet cells arrive as str/float/int/bool/None — normalize to
    trimmed text. Integral floats (openpyxl's 12.0) drop the .0 so
    numeric-looking text columns round-trip."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def check_serial_header(headers: list[str]) -> None:
    if not any(HEADER_MAP.get(h.lower()) == "serial_number" for h in headers):
        raise ImportFileError("missing_serial_column")


def open_csv(content: bytes) -> csv.DictReader:
    try:
        return csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
    except UnicodeDecodeError:
        raise ImportFileError("invalid_csv") from None


def open_xlsx(content: bytes):
    """An openpyxl workbook opened read-only; the caller closes it."""
    import openpyxl
    try:
        return openpyxl.load_workbook(io.BytesIO(content),
                                      read_only=True, data_only=True)
    except Exception:
        raise ImportFileError("invalid_xlsx") from None


def _numbered(raw_rows: list[dict], first_row: int,
              ) -> list[tuple[int, dict, dict]]:
    out: list[tuple[int, dict, dict]] = []
    for i, raw in enumerate(raw_rows):
        text_row = {(k or "").strip(): cell_text(v) for k, v in raw.items()
                    if (k or "").strip()}
        canonical = {c: "" for c in CANONICAL}
        for header, value in text_row.items():
            field = HEADER_MAP.get(header.lower())
            if field:
                canonical[field] = value
        if any(v != "" for v in text_row.values()):   # skip fully blank lines
            out.append((first_row + i, canonical, text_row))
    return out


def present_fields(raw: dict) -> frozenset[str]:
    """The canonical fields whose header is in the row, blank or not: the
    columns of ours that the file carries at all."""
    return frozenset(field for header in raw
                     if (field := HEADER_MAP.get(header.lower())))


def client_row(raw: dict, names: dict[str, str | None]) -> dict:
    """The row under the client's own column names. `names` maps a header in
    the uploaded file to theirs; None drops the column (one we added), and a
    header that is not listed keeps its own name."""
    return {theirs: value for header, value in raw.items()
            if (theirs := names.get(header, header)) is not None}


def parse_upload(filename: str, content: bytes, *, header_row: int = 1,
                 ) -> list[tuple[int, dict, dict]]:
    """Numbered rows from a file whose header is its first line. header_row is
    the line the header had in the client's own file (a cleaned F-T moves it
    to the top), so row numbers stay theirs."""
    if len(content) > MAX_BYTES:
        raise ImportFileError("file_too_large", limit=MAX_BYTES)
    name = filename.lower()
    if name.endswith(".csv"):
        reader = open_csv(content)
        if reader.fieldnames is None:
            raise ImportFileError("invalid_csv")
        check_serial_header([f.strip() for f in reader.fieldnames if f])
        rows = [{(k or "").strip(): v for k, v in r.items() if k}
                for r in reader]
        return _numbered(rows, first_row=header_row + 1)
    if name.endswith((".xlsx", ".xls")):
        wb = open_xlsx(content)
        ws = wb.worksheets[0]
        lines = ws.iter_rows(values_only=True)
        header = [cell_text(h) for h in (next(lines, None) or tuple())]
        if not any(header):
            raise ImportFileError("invalid_xlsx")
        check_serial_header([h for h in header if h])
        # A workbook with no <dimension> record gives rows that stop at their
        # last filled cell; pad them so every row carries every column.
        width = len(header)
        rows = [{h: v for h, v in zip(header, tuple(line) + (None,) * (width - len(line)))
                 if h} for line in lines]
        return _numbered(rows, first_row=header_row + 1)
    raise ImportFileError("unsupported_file")


def build_template_csv() -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=TEMPLATE_HEADERS,
                            lineterminator="\n")
    writer.writeheader()
    writer.writerows(SAMPLE_ROWS)
    return buf.getvalue()


def build_template_xlsx() -> bytes:
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Move Assets"
    ws.append(TEMPLATE_HEADERS)
    for row in SAMPLE_ROWS:
        ws.append([row[c] for c in TEMPLATE_HEADERS])
    ref = wb.create_sheet(REFERENCE_SHEET)
    for line in REFERENCE_LINES:
        ref.append([line] if line else [])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
