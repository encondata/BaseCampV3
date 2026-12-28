"""What an updated From-To changes on a roster row, and the record it leaves
there (`initiative_assets.ft_updated_at`, `ft_location_changed`, `ft_changes`).

The importer (imports/move_assets.py) asks for the values the file has for a
row (`roster_values`), compares them with the row (`changed`), writes only
those, and records them if the row was on the move before (`record`). All
three columns describe one update: the latest that changed the row.

Compared are the wave, disposition, owner, cable info, vendor involved and the
eight location fields. The same value written another way (12 and 12.0,
spaces around a text, a blank and a value never set) is no change.
"""

import json
import uuid
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any

from serversherpa.db.models import InitiativeAsset
from serversherpa.imports.parsing import CANONICAL, TEMPLATE_HEADERS
from serversherpa.labels.generate.refresh import LOCATION_FIELDS
from serversherpa.racks.recheck import RESETTABLE

# The roster columns an updated F-T can change, in the order they are told.
TRACKED: tuple[str, ...] = (
    *LOCATION_FIELDS,
    "priority_wave", "disposition", "owner", "cable_info", "vendor_involved")
DESTINATION_FIELDS = frozenset(c for c in LOCATION_FIELDS if c.startswith("destination_"))
RU_FIELDS = frozenset({"source_ru", "destination_ru"})

# The file's field (parsing.CANONICAL) behind each of them. cable_info has
# eight, each a key of its JSON.
_FIELD_OF = {c: c for c in TRACKED if c != "cable_info"} | {
    "priority_wave": "priority", "vendor_involved": "vendor_involvement"}
CABLE_FIELDS = tuple(f for f in CANONICAL if f.startswith(("data_", "mgmt_")))

_HEADER_OF = dict(zip(CANONICAL, TEMPLATE_HEADERS, strict=True))
LABELS = {c: _HEADER_OF[f] for c, f in _FIELD_OF.items()} | {"priority_wave": "Wave"}

# (ft_updated_at, ft_location_changed, ft_changes) of a row no update changed
NO_RECORD = (None, False, None)


def is_flagged(changes: dict | None) -> bool:
    """True when the asset had progressed past the placement statuses at the
    time of the update, so someone has to look at it."""
    return changes is not None and changes["status"] not in RESETTABLE


# ── reading and comparing values ─────────────────────────────────────

def _text(value: str | None) -> str | None:
    return (value or "").strip() or None


def _ru(value: Any) -> Decimal | None:
    """None for "nan" and "inf" too: no rack unit, and JSON can't hold them."""
    if value is None:
        return None
    number = Decimal(str(value))
    return number if number.is_finite() else None


def _cables(stored: str | None) -> dict | str:
    """`cable_info` as the dict the importer saved ({} when blank), or the
    text itself when it is anything else, such as something typed by hand."""
    text = _text(stored)
    if text is None:
        return {}
    try:
        parsed = json.loads(text)
    except ValueError:
        return text
    return parsed if isinstance(parsed, dict) else text


def _same(column: str, one: Any, other: Any) -> bool:
    if column == "cable_info":
        return _cables(one) == _cables(other)
    if column == "vendor_involved":
        return bool(one) == bool(other)
    read = _ru if column in RU_FIELDS else _text
    return read(one) == read(other)


def roster_values(row: dict, assoc: InitiativeAsset | None) -> dict[str, Any]:
    """The roster columns a parsed row (move_assets.parse_row) has a value
    for, blank or not: those whose column is in the file. Of the cable info
    only the file's own columns are set or removed; the rest stays as `assoc`
    has it. Text there that is not the importer's gives way to the file's."""
    present = row["present"]
    values: dict[str, Any] = {}
    for column in TRACKED:
        if _FIELD_OF.get(column) in present:
            values[column] = _ru(row[column]) if column in RU_FIELDS else row[column]
    if not present.isdisjoint(CABLE_FIELDS):
        stored = _cables(assoc.cable_info if assoc is not None else None)
        cables = dict(stored) if isinstance(stored, dict) else {}
        for field in CABLE_FIELDS:
            if field not in present:
                continue
            if field in row["cable_info"]:
                cables[field] = row["cable_info"][field]
            else:
                cables.pop(field, None)
        values["cable_info"] = json.dumps(cables) if cables else None
    return values


def changed(assoc: InitiativeAsset, values: Mapping[str, Any]) -> dict[str, tuple[Any, Any]]:
    """{roster column: (what it holds, its new value)} for the values that
    differ from the row's."""
    return {column: (getattr(assoc, column), values[column]) for column in TRACKED
            if column in values and not _same(column, getattr(assoc, column), values[column])}


# ── the record ───────────────────────────────────────────────────────

def _plain(column: str, value: Any) -> str | int | float | bool | None:
    """The value as `ft_changes` holds it."""
    if column == "vendor_involved":
        return value
    if column not in RU_FIELDS:
        return _text(value)
    number = _ru(value)
    if number is None:
        return None
    return int(number) if number == number.to_integral_value() else float(number)


def _is_of_job(assoc: InitiativeAsset, job_id: uuid.UUID | None) -> bool:
    return (job_id is not None and assoc.ft_changes is not None
            and assoc.ft_changes["job_id"] == str(job_id))


def before_job(assoc: InitiativeAsset, job_id: uuid.UUID | None) -> tuple:
    """The three columns as this job found them, for `record`. What they held
    is not known anymore once an interrupted run of the job wrote them."""
    if _is_of_job(assoc, job_id):
        return NO_RECORD
    return assoc.ft_updated_at, assoc.ft_location_changed, assoc.ft_changes


def record(assoc: InitiativeAsset, changes: Mapping[str, tuple[Any, Any]], *,
           job_id: uuid.UUID | None, now: datetime, before: tuple = NO_RECORD) -> None:
    """Record on the row what this update changed. The importer never writes
    the row's status, so the one it has now is the one it had then.

    A job may write a row twice: its serial is in the file twice, or the job
    ran again after its worker stopped. The record then says what the job as a
    whole did: the status and each field's `from` stay the first ones, and a
    field that is back at its first value is dropped (except cable info, whose
    values are not kept). If nothing is left, the job changed nothing, and the
    columns go back to `before` (`before_job`)."""
    fields = {column: {"changed": True} if column == "cable_info" else
              {"from": _plain(column, old), "to": _plain(column, new)}
              for column, (old, new) in changes.items()}
    status = assoc.status
    if _is_of_job(assoc, job_id):
        first = assoc.ft_changes["fields"]
        status = assoc.ft_changes["status"]
        for column in fields.keys() & first.keys() - {"cable_info"}:
            fields[column]["from"] = first[column]["from"]
        fields = {column: change for column, change in {**first, **fields}.items()
                  if column == "cable_info" or not _same(column, change["from"], change["to"])}
    if not fields:
        assoc.ft_updated_at, assoc.ft_location_changed, assoc.ft_changes = before
        return
    assoc.ft_updated_at = now
    assoc.ft_location_changed = not fields.keys().isdisjoint(DESTINATION_FIELDS)
    assoc.ft_changes = {"job_id": str(job_id) if job_id else None,
                        "status": status, "fields": fields}


# ── the message ──────────────────────────────────────────────────────

def _shown(column: str, value: Any) -> str:
    if column == "vendor_involved":
        return "blank" if value is None else "Yes" if value else "No"
    if column in RU_FIELDS:
        number = _ru(value)
        return "blank" if number is None else format(number.normalize(), "f")
    return _text(value) or "blank"


def describe(changes: Mapping[str, tuple[Any, Any]]) -> str:
    """The changes as a row's message lists them:
    "Destination Rack: B1 → B2; Owner: Platform → blank; Cable info changed".
    The cable values themselves are never shown."""
    return "; ".join(
        "Cable info changed" if column == "cable_info" else
        f"{LABELS[column]}: {_shown(column, old)} → {_shown(column, new)}"
        for column, (old, new) in changes.items())
