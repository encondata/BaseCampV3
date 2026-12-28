"""The From-To column matches a move remembers: how a new version's matches
join the saved ones, and what the uploads' `ft` field may hold."""

import copy
import json
import uuid
from datetime import UTC, datetime

import pytest

from serversherpa.imports.ft_matches import merge, read_field
from serversherpa.imports.parsing import ImportFileError

PERSON = uuid.uuid4()
NOW = datetime(2026, 12, 28, 14, 30, tzinfo=UTC)

SAVED = {
    "columns": {
        "future rack": {"header": "Future Rack", "target": "destination_rack"},
        "notes": {"header": "Notes", "target": None},
    },
    "last_targets": ["serial_number", "destination_rack"], "sheet": "Sheet1", "header_row": 3,
    "saved_at": "2026-12-01T09:00:00+00:00", "saved_by": str(uuid.uuid4()),
}


def version(columns: dict[str, str | None], last_targets=("serial_number",), sheet="V2",
            header_row=1) -> dict:
    """A version's matches, its columns given as {displayed header: target}."""
    return {"columns": {header.lower(): {"header": header, "target": target}
                        for header, target in columns.items()},
            "last_targets": None if last_targets is None else list(last_targets),
            "sheet": sheet, "header_row": header_row}


def merged(saved: dict | None, new: dict) -> dict:
    return merge(saved, new, person_id=PERSON, now=NOW)


def targets(matches: dict) -> dict[str, str | None]:
    return {key: column["target"] for key, column in matches["columns"].items()}


# ── merge ────────────────────────────────────────────────────────────

def test_the_first_version_is_saved_as_sent():
    new = version({"Future Rack": "destination_rack"}, ["destination_rack"])
    assert merged(None, new) == {**new, "saved_at": NOW.isoformat(), "saved_by": str(PERSON)}


def test_a_column_in_the_new_version_replaces_the_saved_one():
    out = merged(SAVED, version({"FUTURE RACK": None, "Notes": "asset_name"}))
    assert out["columns"] == {"future rack": {"header": "FUTURE RACK", "target": None},
                              "notes": {"header": "Notes", "target": "asset_name"}}


def test_saved_columns_absent_from_the_new_version_stay():
    out = merged(SAVED, version({"Wave": "priority"}, ["serial_number", "priority"]))
    assert targets(out) == {"future rack": "destination_rack", "notes": None, "wave": "priority"}


def test_a_renamed_column_leaves_one_owner_of_its_target():
    out = merged(SAVED, version({"New Rack": "destination_rack"},
                                ["serial_number", "destination_rack"]))
    assert targets(out) == {"new rack": "destination_rack", "notes": None}


def test_a_target_given_to_another_column_is_taken_without_last_targets_too():
    saved = {**SAVED, "columns": {"sw port": {"header": "SW Port", "target": "data_1"}}}
    out = merged(saved, version({"Data 1": "data_1"}, last_targets=None))
    assert targets(out) == {"data 1": "data_1"}


def test_a_target_filled_by_a_column_spelled_like_ours_drops_the_old_match():
    """`Destination Rack` matches itself, so it is only in last_targets."""
    out = merged(SAVED, version({}, ["serial_number", "destination_rack"]))
    assert targets(out) == {"notes": None}


def test_a_column_set_back_to_our_own_name_forgets_its_old_match():
    """Version 2 undoes version 1: Owner is matched to itself again, which
    shows only in last_targets. Version 3 then reads the same as version 2."""
    first = merged(None, version({"Owner": None, "DCIM/Ownership": "owner"}, ["owner"]))
    assert targets(first) == {"owner": None, "dcim/ownership": "owner"}
    undone = version({"DCIM/Ownership": None}, ["owner"])
    second = merged(first, undone)
    assert targets(second) == {"dcim/ownership": None}
    assert targets(merged(second, undone)) == {"dcim/ownership": None}


def test_a_column_moved_to_another_target_and_back_forgets_it_too():
    first = merged(None, version({"Owner": "disposition"}, ["disposition"]))
    assert targets(merged(first, version({}, ["owner"]))) == {}


@pytest.mark.parametrize("columns,last_targets", [
    pytest.param({"DCIM/Ownership": "owner"}, ["owner"], id="a listed column fills owner"),
    pytest.param({"Notes": None}, ["serial_number"], id="nothing fills owner"),
    pytest.param({"Data 1": None}, None, id="a file in our template"),
])
def test_our_own_name_on_skip_stays_while_it_may_still_be_meant(columns, last_targets):
    first = merged(None, version({"Owner": None, "DCIM/Ownership": "owner"}, ["owner"]))
    assert targets(merged(first, version(columns, last_targets)))["owner"] is None


def test_a_file_in_our_template_leaves_the_last_raw_version_as_it_was():
    out = merged(SAVED, version({"Data 1": None}, last_targets=None, sheet="Move Assets"))
    assert targets(out) == {"future rack": "destination_rack", "notes": None, "data 1": None}
    assert (out["last_targets"], out["sheet"], out["header_row"]) == (
        ["serial_number", "destination_rack"], "Sheet1", 3)
    assert (out["saved_at"], out["saved_by"]) == (NOW.isoformat(), str(PERSON))


def test_a_first_file_in_our_template_has_no_raw_version_to_describe():
    out = merged(None, version({"Data 1": "data_1"}, last_targets=None, sheet="Move Assets"))
    assert targets(out) == {"data 1": "data_1"}
    assert (out["last_targets"], out["sheet"], out["header_row"]) == (None, None, None)


def test_a_raw_version_replaces_what_is_known_of_the_last_one():
    out = merged(SAVED, version({}, ["serial_number", "owner"], sheet="Rev B", header_row=5))
    assert (out["last_targets"], out["sheet"], out["header_row"]) == (
        ["serial_number", "owner"], "Rev B", 5)


def test_a_column_that_was_not_saved_is_kept_as_sent():
    console = {"header": "Console", "target": None, "stripped": True}
    first = merged(None, {**version({}), "columns": {"console": console}})
    assert first["columns"] == {"console": console}
    # absent from the next version, then matched by a person
    assert merged(first, version({"Notes": None}))["columns"]["console"] == console
    matched = merged(first, version({"Console": "owner"}, ["owner"]))
    assert matched["columns"] == {"console": {"header": "Console", "target": "owner"}}


def test_a_skip_sent_without_the_mark_does_not_clear_it():
    """Convert Raw F-T has no saved matches, so it can't know the column was
    left out before. Only a match clears the mark."""
    console = {"header": "Console", "target": None, "stripped": True}
    first = merged(None, {**version({}), "columns": {"console": console}})
    sent = version({"CONSOLE": None, "Notes": None})
    before = copy.deepcopy(sent)
    second = merged(first, sent)
    assert second["columns"] == {"console": {**console, "header": "CONSOLE"},
                                 "notes": {"header": "Notes", "target": None}}
    assert sent == before
    matched = merged(second, version({"Console": "owner"}, ["owner"]))
    assert merged(matched, version({"Console": None}))["columns"]["console"] == {
        "header": "Console", "target": None}


def test_the_saved_matches_are_not_edited_in_place():
    before = copy.deepcopy(SAVED)
    merged(SAVED, version({"New Rack": "destination_rack", "Notes": "owner"}))
    assert SAVED == before


# ── the form field ───────────────────────────────────────────────────

def field(**over) -> dict:
    return {"header_row": 3, "names": {"Destination Rack": "Future Rack", "Serial Number": None},
            "matches": version({"Future Rack": "destination_rack", "Notes": None},
                               ["destination_rack"], header_row=3), **over}


def with_matches(**over) -> dict:
    return field(matches={**field()["matches"], **over})


def test_a_good_field_is_read():
    sent = read_field(json.dumps(field()))
    assert (sent.header_row, sent.names) == (3, field()["names"])
    assert sent.matches.model_dump() == field()["matches"]


def test_no_field_and_no_matches_are_fine():
    assert read_field(None) is None
    assert read_field(json.dumps(field(matches=None))).matches is None


def test_stripped_is_read_and_kept_only_when_true():
    sent = read_field(json.dumps(with_matches(columns={
        "console": {"header": "Console", "target": None, "stripped": True},
        "notes": {"header": "Notes", "target": None, "stripped": False}})))
    assert sent.matches.model_dump()["columns"] == {
        "console": {"header": "Console", "target": None, "stripped": True},
        "notes": {"header": "Notes", "target": None}}


@pytest.mark.parametrize("sent", [
    pytest.param("{not json", id="not json"),
    pytest.param("null", id="null"),
    pytest.param("[]", id="a list"),
    pytest.param({"header_row": 1, "names": {}}, id="matches missing"),
    pytest.param(field(extra=1), id="an extra key"),
    pytest.param(field(header_row=0), id="header row 0"),
    pytest.param(field(header_row="3"), id="header row as text"),
    pytest.param(field(header_row=True), id="header row true"),
    pytest.param(field(names={"Owner": 4}), id="a number as a name"),
    pytest.param(field(names={"Owner": "a\x00b"}), id="a null character in a name"),
    pytest.param(field(names=["Owner"]), id="names as a list"),
    pytest.param(with_matches(saved_at="2026-12-28"), id="an extra key in matches"),
    pytest.param(with_matches(header_row=0), id="header row 0 in matches"),
    pytest.param(with_matches(sheet=2), id="sheet as a number"),
    pytest.param(with_matches(sheet="a\x00b"), id="a null character in the sheet"),
    pytest.param(with_matches(last_targets=["Destination Rack"]), id="last target unknown"),
    pytest.param(with_matches(columns=version({"Rack": "rack"})["columns"]), id="target unknown"),
    pytest.param(with_matches(columns={"Rack": {"header": "Rack", "target": None}}),
                 id="a key not in lower case"),
    pytest.param(with_matches(columns={"rack": {"header": "Rack #", "target": None}}),
                 id="a key that is another header's"),
    pytest.param(with_matches(columns={"rack": {"header": "Rack"}}), id="target missing"),
    pytest.param(with_matches(columns={"rack": {"header": "Rack", "target": None, "sample": "B1"}}),
                 id="a cell value"),
    pytest.param(with_matches(columns={"rack": {"header": "Rack", "target": "source_rack",
                                                "stripped": True}}), id="stripped with a target"),
    pytest.param(with_matches(columns={"rack": {"header": "Rack", "target": None,
                                                "stripped": "10.0.0.1"}}), id="stripped as text"),
    pytest.param(with_matches(columns=version(
        {"Rack": "source_rack", "Rack #": "source_rack"})["columns"]), id="one target twice"),
])
def test_a_malformed_field_is_refused_by_code_alone(sent):
    with pytest.raises(ImportFileError) as caught:
        read_field(sent if isinstance(sent, str) else json.dumps(sent))
    assert (caught.value.code, caught.value.extra) == ("invalid_ft", {})
    assert str(caught.value) == "invalid_ft"
    assert caught.value.__suppress_context__      # the parser's own error quotes the content


def test_two_skipped_columns_are_not_one_target_twice():
    sent = with_matches(columns=version({"Notes": None, "Rack": None})["columns"])
    assert set(read_field(json.dumps(sent)).matches.columns) == {"notes", "rack"}
