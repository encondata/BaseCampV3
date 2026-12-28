"""When an updated F-T's change to a roster row is worth flagging: only an
asset that had progressed past the placement statuses at the time."""

import pytest

from serversherpa.imports.ft_record import is_flagged


@pytest.mark.parametrize("status,flagged", [
    ("loaded_in_system", False), ("location_collision", False), ("orphan_node", False),
    ("labeled", True), ("on_truck", True), ("complete", True)])
def test_flag_needs_a_status_past_loaded(status, flagged):
    assert is_flagged({"job_id": None, "status": status, "fields": {}}) is flagged


def test_no_record_is_not_flagged():
    assert is_flagged(None) is False
