"""gather() pulls an initiative + its asset roster + earliest-per-status
scan progress into plain dataclasses; columns_for() slices that into the
pipeline/all column sets. Port of V2's `run()`
(api/reports/scan_history_report.py) — see docs/superpowers/specs/
2026-09-11-move-scan-history-design.md."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from serversherpa.db.models import (
    Asset, Client, Initiative, InitiativeAsset, ProcessedScan, Site, StatusValue,
)
from serversherpa.reports.move_report.gather import InitiativeUnavailable as MoveReportUnavailable
from serversherpa.reports.move_scan_history.gather import (
    PIPELINE_STATUS_KEYS, InitiativeUnavailable, columns_for, gather,
)

T0 = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


def _scan(asset_id, status, scanned_at, *, archived_at=None, initiative_id=None,
          off_move=False):
    return ProcessedScan(
        initiative_id=initiative_id, off_move=off_move,
        scanned_value=f"EPC-{asset_id}-{status}-{scanned_at.isoformat()}",
        scan_type="rfid", scanned_at=scanned_at, processed_at=scanned_at,
        match_type="asset", asset_id=asset_id, status=status, archived_at=archived_at)


async def _seed_move(db):
    client = Client(name="Acme")
    src = Site(name="DC-A", status="active")
    dst = Site(name="DC-B", status="active")
    db.add_all([client, src, dst])
    await db.flush()
    ini = Initiative(name="NAP11 Move", initiative_type="move", status="planned",
                     client_id=client.id, origin_site_id=src.id, destination_site_id=dst.id,
                     scheduled_start=datetime(2026, 3, 15, 9, 0, tzinfo=UTC))
    db.add(ini)
    await db.flush()

    # Legacy (human) Asset IDs assigned out of insertion order, to prove
    # gather() sorts the roster by Asset.legacy_id, not insertion order.
    asset_a = Asset(legacy_id=300, serial_number="SN-A", name="Asset A")
    asset_b = Asset(legacy_id=100, serial_number="SN-B", name="Asset B")
    asset_c = Asset(legacy_id=200, serial_number="SN-C", name="Asset C")
    db.add_all([asset_a, asset_b, asset_c])
    await db.flush()

    db.add_all([
        InitiativeAsset(initiative_id=ini.id, asset_id=asset_a.id),
        InitiativeAsset(initiative_id=ini.id, asset_id=asset_b.id),
        InitiativeAsset(initiative_id=ini.id, asset_id=asset_c.id),
    ])

    # A status outside the canonical (conftest-restored) asset vocabulary,
    # marked inactive — was scanned on this move (see below), so it must
    # still surface as a column in both modes (nothing scanned is
    # hidden). A second inactive status that is never scanned proves the
    # contrast: no scans means no column, in either mode.
    db.add_all([
        StatusValue(record_type="asset", key="deprecated_test",
                   label="Deprecated Test", color="#000000", sort_order=999,
                   is_active=False),
        StatusValue(record_type="asset", key="retired_test",
                   label="Retired Test", color="#000000", sort_order=999,
                   is_active=False),
    ])
    await db.flush()

    db.add_all([
        # duplicate (asset, status) with different times -> earliest kept
        _scan(asset_b.id, "complete", T0 + timedelta(hours=2)),
        _scan(asset_b.id, "complete", T0 + timedelta(hours=1)),
        # null-status scan -> ignored
        _scan(asset_c.id, None, T0 + timedelta(hours=3)),
        # archived scan -> ignored
        _scan(asset_c.id, "qa", T0 + timedelta(hours=4), archived_at=T0 + timedelta(hours=5)),
        # off-pipeline (but active) status -> appended after 'complete' in pipeline mode
        _scan(asset_a.id, "cabling", T0 + timedelta(minutes=30)),
        # inactive status, still a valid (non-null, non-archived) scan
        _scan(asset_c.id, "deprecated_test", T0 + timedelta(hours=6)),
    ])
    await db.commit()
    return ini


async def test_gather_roster_ordered_by_legacy_id(db):
    ini = await _seed_move(db)
    data = await gather(db, ini.id)
    assert [a.asset_id for a in data.assets] == [100, 200, 300]
    assert [a.serial_number for a in data.assets] == ["SN-B", "SN-C", "SN-A"]
    assert [a.name for a in data.assets] == ["Asset B", "Asset C", "Asset A"]


async def test_gather_move_fields(db):
    ini = await _seed_move(db)
    data = await gather(db, ini.id)
    assert data.initiative_id == ini.id
    assert data.name == "NAP11 Move"
    assert data.client_name == "Acme"
    assert data.scheduled_start == datetime(2026, 3, 15, 9, 0, tzinfo=UTC)
    assert data.source_name == "DC-A"
    assert data.destination_name == "DC-B"


async def test_gather_dedupes_to_earliest_scan_per_asset_status(db):
    ini = await _seed_move(db)
    data = await gather(db, ini.id)
    # asset_b (legacy 100): only the earlier of the two 'complete' scans
    [hit] = data.scan_progress[100]
    assert hit.status_key == "complete" and hit.at == T0 + timedelta(hours=1)


async def test_gather_ignores_null_status_and_archived_scans(db):
    ini = await _seed_move(db)
    data = await gather(db, ini.id)
    # asset_c (legacy 200) had a null-status scan and an archived 'qa'
    # scan — neither counts, only the (active, non-null) deprecated_test one
    [hit] = data.scan_progress[200]
    assert hit.status_key == "deprecated_test"


async def test_gather_scanned_assets_and_last_scan_at(db):
    ini = await _seed_move(db)
    data = await gather(db, ini.id)
    # a (cabling), b (complete), c (deprecated_test) all have >=1 valid hit
    assert data.scanned_assets == 3
    assert data.total_assets == 3
    assert data.last_scan_at == T0 + timedelta(hours=6)


async def test_gather_completion_by_complete_status(db):
    ini = await _seed_move(db)
    data = await gather(db, ini.id)
    # only asset_b (legacy 100) reached 'complete'
    assert data.completed == 1
    assert data.completion_pct == round(1 / 3 * 100)


async def test_pipeline_status_keys_matches_v2_order():
    assert PIPELINE_STATUS_KEYS == (
        "pre_stage", "rfid_1_cage_exit", "labeled", "rfid_2_loading_dock",
        "pack_logistics", "in_container", "in_transit", "received", "un_pack",
        "rfid_3_staging", "rfid_4_into_cage", "re_racked", "qa", "complete",
    )


async def test_columns_for_pipeline_appends_off_pipeline_scanned_status(db):
    ini = await _seed_move(db)
    data = await gather(db, ini.id)
    cols = columns_for(data, "pipeline")
    assert [c.key for c in cols[:14]] == list(PIPELINE_STATUS_KEYS)
    # appended after 'complete': 'cabling' (progress_weight 85) sorts
    # before 'deprecated_test' (no progress_weight — nulls last)
    assert [c.key for c in cols[14:]] == ["cabling", "deprecated_test"]
    complete_col = next(c for c in cols if c.key == "complete")
    assert complete_col.scan_count == 1
    cabling_col = next(c for c in cols if c.key == "cabling")
    assert cabling_col.in_pipeline is False and cabling_col.scan_count == 1


async def test_columns_for_surfaces_scanned_inactive_status_but_not_unscanned_one(db):
    """A status the vocabulary has deactivated must not vanish from the
    Overview grid just because a move actually scanned through it before
    deactivation — the spec is explicit that pipeline mode "appends any
    status that was actually scanned … so nothing is hidden", and "all"
    mode is a superset of pipeline. An inactive status with zero scans
    on this move is the contrasting case: still not a column, in either
    mode."""
    ini = await _seed_move(db)
    data = await gather(db, ini.id)
    pipeline_keys = {c.key for c in columns_for(data, "pipeline")}
    all_keys = {c.key for c in columns_for(data, "all")}

    assert "deprecated_test" in pipeline_keys   # inactive, but scanned
    assert "deprecated_test" in all_keys
    deprecated_col = next(c for c in columns_for(data, "all") if c.key == "deprecated_test")
    assert deprecated_col.in_pipeline is False and deprecated_col.scan_count == 1

    assert "retired_test" not in pipeline_keys  # inactive, never scanned
    assert "retired_test" not in all_keys


async def test_columns_for_all_includes_pipeline_then_other_statuses(db):
    ini = await _seed_move(db)
    data = await gather(db, ini.id)
    cols = columns_for(data, "all")
    assert [c.key for c in cols[:14]] == list(PIPELINE_STATUS_KEYS)
    tail_keys = {c.key for c in cols[14:]}
    assert "cabling" in tail_keys and "deprecated_test" in tail_keys
    assert "retired_test" not in tail_keys       # inactive, never scanned — excluded
    assert all(not c.in_pipeline for c in cols[14:])


async def test_columns_for_unknown_mode_raises(db):
    ini = await _seed_move(db)
    data = await gather(db, ini.id)
    with pytest.raises(ValueError):
        columns_for(data, "bogus")


async def test_gather_empty_move(db):
    client = Client(name="Acme")
    db.add(client)
    await db.flush()
    ini = Initiative(name="Empty Move", initiative_type="move", status="planned",
                     client_id=client.id)
    db.add(ini)
    await db.commit()

    data = await gather(db, ini.id)
    assert data.assets == []
    assert data.total_assets == 0
    assert data.scanned_assets == 0
    assert data.completed == 0
    assert data.completion_pct == 0
    assert data.last_scan_at is None
    assert data.scan_progress == {}
    # no client/site name required to be N/A here — that's an xlsx concern
    pipeline_cols = columns_for(data, "pipeline")
    assert [c.key for c in pipeline_cols] == list(PIPELINE_STATUS_KEYS)
    assert all(c.scan_count == 0 for c in pipeline_cols)


async def test_gather_rejects_missing_or_archived_initiative(db):
    with pytest.raises(InitiativeUnavailable):
        await gather(db, uuid4())

    ini = Initiative(name="Old Move", initiative_type="move", status="completed",
                     archived_at=datetime.now(UTC))
    db.add(ini)
    await db.commit()
    with pytest.raises(InitiativeUnavailable):
        await gather(db, ini.id)


def test_initiative_unavailable_is_shared_with_move_report():
    """reports/worker.py only catches move_report.gather.InitiativeUnavailable
    — this module MUST reuse that exact class (not a lookalike) so a
    move_scan_history run failure maps onto the same 'initiative_unavailable'
    error without any change to worker.py."""
    assert InitiativeUnavailable is MoveReportUnavailable


async def test_report_hides_unscanned_dev_only_column(db):
    """A non-developer's report has no column for an unscanned status only developers are
    offered; a scanned one still appears. A developer's report has both."""
    from sqlalchemy import update

    ini = await _seed_move(db)
    dev_only = {"portal": "dev", "kiosk_web": "dev", "kiosk_app": "dev"}
    await db.execute(update(StatusValue).where(
        StatusValue.record_type == "asset", StatusValue.key.in_(["cabling", "e_waste"]))
        .values(availability=dev_only, is_active=True))
    await db.commit()
    # cabling was scanned on the move; e_waste was not

    keys = {c.key for c in (await gather(db, ini.id)).statuses}
    assert "cabling" in keys and "e_waste" not in keys
    keys = {c.key for c in (await gather(db, ini.id, developer=True)).statuses}
    assert "cabling" in keys and "e_waste" in keys


# ── which scans count for a move ────────────────────────────────────


async def _server(db):
    asset = Asset(legacy_id=500, serial_number="SN-R", name="Reused")
    db.add(asset)
    await db.flush()
    return asset


async def _move(db, name, asset, *, added_at=T0, archived_at=None):
    """A move whose roster got `asset` at `added_at`."""
    ini = Initiative(name=name, initiative_type="move", status="planned",
                     archived_at=archived_at)
    db.add(ini)
    await db.flush()
    db.add(InitiativeAsset(initiative_id=ini.id, asset_id=asset.id, created_at=added_at))
    await db.flush()
    return ini


async def _counted(db, ini):
    data = await gather(db, ini.id)
    return {h.status_key for h in data.scan_progress.get(500, ())}


async def test_scans_from_another_move_are_left_out(db):
    server = await _server(db)
    old = await _move(db, "Old Move", server)
    new = await _move(db, "New Move", server, added_at=T0 + timedelta(days=30))
    db.add_all([
        _scan(server.id, "complete", T0 + timedelta(hours=1), initiative_id=old.id),
        _scan(server.id, "labeled", T0 + timedelta(days=31), initiative_id=new.id),
    ])
    await db.commit()

    data = await gather(db, new.id)
    assert [h.status_key for h in data.scan_progress[500]] == ["labeled"]
    assert data.completed == 0
    assert await _counted(db, old) == {"complete"}


async def test_scan_naming_another_move_is_left_out_when_the_server_has_one_move(db):
    server = await _server(db)
    ini = await _move(db, "Move", server)
    other = Initiative(name="Other Move", initiative_type="move", status="planned")
    db.add(other)
    await db.flush()
    db.add(_scan(server.id, "complete", T0 + timedelta(hours=1), initiative_id=other.id))
    await db.commit()

    assert await _counted(db, ini) == set()


async def test_scan_naming_the_later_move_is_left_out_of_the_first(db):
    """Even one taken before the later roster had the server."""
    server = await _server(db)
    first = await _move(db, "First", server)
    second = await _move(db, "Second", server, added_at=T0 + timedelta(days=30))
    db.add(_scan(server.id, "complete", T0 + timedelta(days=1), initiative_id=second.id))
    await db.commit()

    assert await _counted(db, first) == set()
    assert await _counted(db, second) == {"complete"}


async def test_another_servers_move_does_not_hold_back_a_scan_naming_no_move(db):
    server = await _server(db)
    ini = await _move(db, "Move", server)
    neighbor = Asset(legacy_id=501, serial_number="SN-N", name="Neighbor")
    db.add(neighbor)
    await db.flush()
    await _move(db, "Neighbor Move", neighbor)
    db.add(_scan(server.id, "complete", T0 + timedelta(hours=1)))
    await db.commit()

    assert await _counted(db, ini) == {"complete"}


async def test_off_move_sightings_are_left_out(db):
    server = await _server(db)
    ini = await _move(db, "Move", server)
    db.add_all([
        _scan(server.id, "complete", T0 + timedelta(hours=1), initiative_id=ini.id,
              off_move=True),
        _scan(server.id, "qa", T0 + timedelta(hours=2), off_move=True),
    ])
    await db.commit()

    data = await gather(db, ini.id)
    assert data.scan_progress == {}
    assert data.scanned_assets == 0 and data.completed == 0


async def test_scan_naming_no_move_counts_when_the_server_has_one_move(db):
    server = await _server(db)
    ini = await _move(db, "Move", server)
    db.add_all([
        _scan(server.id, "complete", T0 + timedelta(hours=1)),
        # taken before the server was on the roster: still the only move
        _scan(server.id, "qa", T0 - timedelta(days=1)),
    ])
    await db.commit()

    assert await _counted(db, ini) == {"complete", "qa"}


@pytest.mark.parametrize("archived_at", [None, T0])
async def test_scan_naming_no_move_is_left_out_when_the_server_has_two(db, archived_at):
    """An archived move counts as another move too."""
    server = await _server(db)
    other = await _move(db, "Other Move", server, archived_at=archived_at)
    ini = await _move(db, "Move", server, added_at=T0 + timedelta(days=1))
    db.add_all([
        _scan(server.id, "complete", T0 + timedelta(days=2)),
        _scan(server.id, "qa", T0 + timedelta(days=2), initiative_id=ini.id),
    ])
    await db.commit()

    assert await _counted(db, ini) == {"qa"}
    if archived_at is None:
        assert await _counted(db, other) == set()


async def test_old_scan_between_two_rosters_counts_for_the_first_move_only(db):
    server = await _server(db)
    first = await _move(db, "First", server)
    second = await _move(db, "Second", server, added_at=T0 + timedelta(days=30))
    db.add_all([
        _scan(server.id, "complete", T0 + timedelta(days=1)),
        # taken the moment the first roster got the server
        _scan(server.id, "qa", T0),
        # taken the moment the second roster got it: neither move's
        _scan(server.id, "labeled", T0 + timedelta(days=30)),
    ])
    await db.commit()

    assert await _counted(db, first) == {"complete", "qa"}
    assert await _counted(db, second) == set()


async def test_scan_older_than_both_rosters_is_left_out_of_both(db):
    server = await _server(db)
    first = await _move(db, "First", server)
    second = await _move(db, "Second", server, added_at=T0 + timedelta(days=30))
    db.add(_scan(server.id, "complete", T0 - timedelta(days=1)))
    await db.commit()

    assert await _counted(db, first) == set()
    assert await _counted(db, second) == set()
