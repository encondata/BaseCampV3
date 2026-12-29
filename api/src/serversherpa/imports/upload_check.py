"""The last refusal of a client's raw From-To file before it is stored.

The portal strips the columns we never keep before it uploads; this stops a
file sent some other way. Only the header row is read, plus whether another
sheet has anything in it. Cell values never go into an error.
"""

import csv

from serversherpa.imports.parsing import (
    HEADER_MAP,
    REFERENCE_LINES,
    REFERENCE_SHEET,
    ImportFileError,
    cell_text,
    check_serial_header,
    open_csv,
    open_xlsx,
)
from serversherpa.imports.sensitive import sensitive_kind


def _csv_headers(content: bytes) -> list[str]:
    try:
        return [h.strip() for h in open_csv(content).fieldnames or []]
    except csv.Error:
        raise ImportFileError("invalid_csv") from None


def _xlsx_headers(content: bytes) -> tuple[list[str], bool]:
    """(the first sheet's header row, does another sheet have data)."""
    wb = open_xlsx(content)
    try:
        first, *others = wb.worksheets
        # never trust the size a file states for itself: it can hide cells
        first.reset_dimensions()
        headers = [cell_text(h) for h in next(first.iter_rows(values_only=True), ())]
        more = False
        for ws in others:
            ws.reset_dimensions()
            # our own Reference text is not data; anything else typed there is
            ours = set(REFERENCE_LINES) if ws.title == REFERENCE_SHEET else set()
            ours.add("")
            if any(cell_text(v) not in ours
                   for row in ws.iter_rows(values_only=True) for v in row):
                more = True
                break
    except Exception:   # read-only sheets are parsed as they are read
        raise ImportFileError("invalid_xlsx") from None
    finally:
        wb.close()
    if not any(headers):
        raise ImportFileError("invalid_xlsx")
    return headers, more


def check_upload(filename: str, content: bytes) -> None:
    """Raise ImportFileError if this file must not be stored."""
    if filename.lower().endswith(".csv"):
        headers, more_sheets = _csv_headers(content), False
    else:
        headers, more_sheets = _xlsx_headers(content)
    # first: without a header row, what we would name below could be values
    check_serial_header(headers)
    if more_sheets:
        raise ImportFileError("several_sheets")
    # columns the importer knows (our own Data 1-6 and Mgmt 1-2) pass
    refused = [h for h in headers
               if h.lower() not in HEADER_MAP and sensitive_kind(h)]
    if refused:
        raise ImportFileError("sensitive_columns", columns=refused)
