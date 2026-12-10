import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import text

from serversherpa.db.models import StatusValue
from serversherpa.status.availability import (
    SURFACES,
    derived_is_active,
    effective_availability,
    includes_developer_only,
    offered,
    pickable_asset_statuses,
    surface_for_sub_type,
    validate_availability,
)


def row(avail, is_active=True, key="k", sort_order=0, label="L"):
    return StatusValue(record_type="asset", key=key, label=label, color="#000",
                       sort_order=sort_order, is_active=is_active,
                       availability=avail)


def all_(v):
    return {s: v for s in SURFACES}


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("value", ["yes", "no", "dev"])
@pytest.mark.parametrize("developer", [True, False])
def test_offered_matrix(surface, value, developer):
    r = row({**all_("no"), surface: value})
    assert offered(r, surface, developer) is (
        value == "yes" or (value == "dev" and developer))


def test_offered_any_surface():
    r = row({"portal": "no", "kiosk_web": "no", "kiosk_app": "dev"})
    assert offered(r, "any", True)
    assert not offered(r, "any", False)
    r = row({"portal": "no", "kiosk_web": "yes", "kiosk_app": "no"})
    assert offered(r, "any", False)


def test_no_surface_needs_both_kiosks():
    r = row({"portal": "yes", "kiosk_web": "yes", "kiosk_app": "no"})
    assert not offered(r, None, True)
    r = row({"portal": "no", "kiosk_web": "dev", "kiosk_app": "yes"})
    assert offered(r, None, True)
    assert not offered(r, None, False)


def test_null_availability_follows_is_active():
    assert effective_availability(row(None, True)) == all_("yes")
    assert effective_availability(row(None, False)) == all_("no")


def test_validate_availability():
    good = all_("dev")
    assert validate_availability(good) == good
    bad = [
        {"portal": "yes", "kiosk_web": "yes"},
        {**all_("yes"), "extra": "yes"},
        {**all_("yes"), "portal": "maybe"},
        "yes",
        None,
    ]
    for value in bad:
        with pytest.raises(ValueError):
            validate_availability(value)


def test_derived_is_active():
    assert derived_is_active(all_("no")) is False
    assert derived_is_active({**all_("no"), "kiosk_app": "dev"}) is True


@pytest.mark.parametrize("sub_type,expected", [
    ("web", "kiosk_web"), ("laptop", "kiosk_web"), ("pi", "kiosk_web"),
    ("android", "kiosk_app"), ("zebra", "kiosk_app"), ("ios", "kiosk_app"),
    (None, None), ("router", None)])
def test_surface_for_sub_type(sub_type, expected):
    assert surface_for_sub_type(sub_type) == expected


def test_includes_developer_only():
    rows = [row(all_("yes")), row({**all_("yes"), "kiosk_app": "dev"})]
    assert includes_developer_only(rows, "kiosk_app")
    assert not includes_developer_only(rows, "portal")
    assert not includes_developer_only([row(all_("no"))], "portal")


async def test_pickable_asset_statuses_orders_and_filters(db):
    await db.execute(text("DELETE FROM status_values WHERE record_type = 'asset'"))
    for key, label, order, avail in [
        ("a_b", "Item 10", 2, all_("yes")),
        ("a_c", "Item 2", 2, all_("yes")),
        ("a_a", "Zed", 1, all_("yes")),
        ("a_dev", "Dev only", 0, {**all_("no"), "kiosk_app": "dev"}),
        ("a_no", "Hidden", 0, {**all_("yes"), "kiosk_app": "no"}),
    ]:
        db.add(row(avail, key=key, label=label, sort_order=order))
    await db.commit()
    got = await pickable_asset_statuses(db, "kiosk_app", False)
    assert [r.key for r in got] == ["a_a", "a_c", "a_b"]
    got = await pickable_asset_statuses(db, "kiosk_app", True)
    assert [r.key for r in got] == ["a_dev", "a_a", "a_c", "a_b"]


async def test_migration_backfills_asset_rows(db):
    path = (Path(__file__).parents[1] / "migrations/versions"
            / "0134_status_availability.py")
    spec = importlib.util.spec_from_file_location("mig0134", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    await db.execute(text("DELETE FROM status_values WHERE key LIKE 'zz_bf_%'"))
    await db.execute(text("""
        INSERT INTO status_values (record_type, key, label, color, is_active)
        VALUES ('asset','zz_bf_on','On','#000',true),
               ('asset','zz_bf_off','Off','#000',false),
               ('site','zz_bf_site','Site','#000',true)"""))
    await db.execute(text(mod.BACKFILL_SQL))
    got = {k: a for k, a in (await db.execute(text(
        "SELECT key, availability FROM status_values "
        "WHERE key LIKE 'zz_bf_%'"))).all()}
    await db.execute(text("DELETE FROM status_values WHERE key LIKE 'zz_bf_%'"))
    await db.commit()
    assert got["zz_bf_on"] == all_("yes")
    assert got["zz_bf_off"] == all_("no")
    assert got["zz_bf_site"] is None


async def test_person_is_developer(db):
    from datetime import UTC, datetime

    from serversherpa.db.models import Person, PersonRole
    from serversherpa.status.availability import person_is_developer

    people = [Person(first_name="P", last_name=n) for n in ("Dev", "Revoked", "Staff")]
    db.add_all(people)
    await db.flush()
    dev, revoked, staff = people
    db.add_all([PersonRole(person_id=dev.id, role="developer"),
                PersonRole(person_id=revoked.id, role="developer",
                           revoked_at=datetime.now(UTC)),
                PersonRole(person_id=staff.id, role="staff")])
    await db.commit()
    assert await person_is_developer(db, dev.id) is True
    assert await person_is_developer(db, revoked.id) is False
    assert await person_is_developer(db, staff.id) is False
    assert await person_is_developer(db, None) is False


def test_surface_for_sub_type_ignores_case():
    assert surface_for_sub_type("Android") == "kiosk_app"
    assert surface_for_sub_type("WEB") == "kiosk_web"
