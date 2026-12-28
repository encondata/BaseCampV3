"""What an updated From-To changes on a roster row, how it is recorded, and
when it is worth flagging: only for an asset that had progressed past the
placement statuses at the time."""

import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from serversherpa.db.models import InitiativeAsset
from serversherpa.imports.ft_record import (
    changed,
    describe,
    is_flagged,
    record,
    roster_values,
)
from serversherpa.imports.move_assets import parse_row
from serversherpa.imports.parsing import CANONICAL


@pytest.mark.parametrize("status,flagged", [
    ("loaded_in_system", False), ("location_collision", False), ("orphan_node", False),
    ("labeled", True), ("on_truck", True), ("complete", True)])
def test_flag_needs_a_status_past_loaded(status, flagged):
    assert is_flagged({"job_id": None, "status": status, "fields": {}}) is flagged


def test_no_record_is_not_flagged():
    assert is_flagged(None) is False


# ── comparing a row with the roster ──────────────────────────────────

def _file_row(columns: str, **over) -> dict:
    """A parsed row of a file that has these canonical fields as columns."""
    canonical = {c: "" for c in CANONICAL} | {"serial_number": "sn-1"} | over
    return parse_row(2, canonical, {}, generate_serials=False,
                     present=frozenset(["serial_number", *columns.split()]))


def _changes(row: dict, **stored) -> dict:
    assoc = InitiativeAsset(**stored)
    return changed(assoc, roster_values(row, assoc))


def test_roster_values_has_only_the_columns_in_the_file():
    row = _file_row("priority vendor_involvement destination_ru owner", priority="W1",
                    destination_ru="12.5", disposition="Relocate")
    assert roster_values(row, None) == {
        "priority_wave": "W1", "vendor_involved": False, "owner": None,
        "destination_ru": Decimal("12.5")}
    assert roster_values(_file_row("rfid_tag asset_name"), None) == {}


@pytest.mark.parametrize("columns, stored, new", [
    # only the file's cable columns are set or removed
    ("data_1", '{"data_1": "a", "data_2": "b"}', {"data_1": "x", "data_2": "b"}),
    ("data_1 data_2", '{"data_1": "a", "data_2": "b"}', {"data_1": "x"}),
    # text that isn't ours gives way to the file's
    ("data_1", "see the drawing", {"data_1": "x"}),
    ("data_1", '["a"]', {"data_1": "x"}),
    ("data_1", None, {"data_1": "x"}),
    ("data_1", " ", {"data_1": "x"}),
], ids=["merged", "removed", "typed text", "other JSON", "null", "blank"])
def test_cable_info_is_merged(columns, stored, new):
    values = roster_values(_file_row(columns, data_1="x"), InitiativeAsset(cable_info=stored))
    assert json.loads(values["cable_info"]) == new


def test_typed_cable_text_stays_unless_the_file_has_a_cable_column():
    assert "cable_info" not in roster_values(
        _file_row("owner"), InitiativeAsset(cable_info="see the drawing"))
    assert _changes(_file_row("data_1"), cable_info="see the drawing") == {
        "cable_info": ("see the drawing", None)}


@pytest.mark.parametrize("columns, over, stored", [
    ("owner", {}, {"owner": None}),
    ("owner", {}, {"owner": "  "}),
    ("owner", {"owner": "Ops"}, {"owner": " Ops "}),
    ("vendor_involvement", {}, {"vendor_involved": None}),
    ("vendor_involvement", {}, {"vendor_involved": False}),
    ("destination_ru", {"destination_ru": "12.0"}, {"destination_ru": Decimal("12.00")}),
    # a cell that says "nan" is no rack unit, and neither is one stored earlier
    ("destination_ru", {"destination_ru": "nan"}, {"destination_ru": None}),
    ("destination_ru", {}, {"destination_ru": Decimal("NaN")}),
    ("data_1 data_2", {"data_1": "a", "data_2": "b"},
     {"cable_info": '{"data_2": "b", "data_1": "a"}'}),
    ("data_1", {}, {"cable_info": None}),
    ("data_1", {}, {"cable_info": "{}"}),
])
def test_the_same_value_written_another_way_is_no_change(columns, over, stored):
    assert _changes(_file_row(columns, **over), **stored) == {}


# ── the record and the message ───────────────────────────────────────

NOW = datetime(2026, 12, 28, 14, 5, tzinfo=UTC)


def test_record_holds_plain_json_values():
    row = InitiativeAsset(status="racked", source_ru=Decimal("3.5"), destination_ru=Decimal("12.0"),
                          owner="", vendor_involved=True, cable_info='{"data_1": "secret"}')
    file_row = _file_row("source_ru destination_ru owner vendor_involvement data_1",
                         destination_ru="100", owner="Ops", data_1="other")
    changes = changed(row, roster_values(file_row, row))
    record(row, changes, job_id=None, now=NOW)
    assert (row.ft_updated_at, row.ft_location_changed) == (NOW, True)
    assert row.ft_changes == {"job_id": None, "status": "racked", "fields": {
        "source_ru": {"from": 3.5, "to": None},
        "destination_ru": {"from": 12, "to": 100},
        "owner": {"from": None, "to": "Ops"},
        "cable_info": {"changed": True},
        "vendor_involved": {"from": True, "to": False}}}
    assert json.dumps(row.ft_changes)                      # no Decimal left in it


def test_record_reassigns_the_json():
    """JSONB has no mutation tracking: an edit in place is never saved."""
    job = uuid.uuid4()
    row = InitiativeAsset(status="racked")
    record(row, {"owner": ("a", "b")}, job_id=job, now=NOW)
    first = row.ft_changes
    kept = json.loads(json.dumps(first))
    record(row, {"disposition": ("c", "d")}, job_id=job, now=NOW)
    assert row.ft_changes is not first and first == kept
    assert set(row.ft_changes["fields"]) == {"owner", "disposition"}


def test_without_a_job_a_second_update_is_a_new_one():
    row = InitiativeAsset(status="racked")
    record(row, {"owner": ("a", "b")}, job_id=None, now=NOW)
    record(row, {"owner": ("b", "c")}, job_id=None, now=NOW)
    assert row.ft_changes["fields"] == {"owner": {"from": "b", "to": "c"}}


def test_a_job_whose_writes_cancel_out_leaves_no_record_of_its_own():
    job = uuid.uuid4()
    row = InitiativeAsset(status="racked")
    record(row, {"owner": ("a", "b"), "vendor_involved": (None, True)}, job_id=job, now=NOW)
    record(row, {"owner": ("b", "a"), "vendor_involved": (True, False)}, job_id=job, now=NOW)
    assert (row.ft_updated_at, row.ft_location_changed, row.ft_changes) == (None, False, None)


def test_describe_names_the_columns_as_the_template_does():
    assert describe({
        "destination_rack": ("B1", "B2"), "destination_ru": (Decimal("100"), Decimal("3.50")),
        "priority_wave": ("", "Wave 2"), "owner": ("Platform", None),
        "cable_info": ("x", "y"), "vendor_involved": (True, False)}) == (
        "Destination Rack: B1 → B2; Destination RU: 100 → 3.5; Wave: blank → Wave 2; "
        "Owner: Platform → blank; Cable info changed; Vendor Involvement: Yes → No")
