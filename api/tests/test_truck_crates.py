"""trucks/crates.py: the one place a crate goes onto or comes off a truck. The routes and the
import have their own tests; these are about two transactions at once."""

import asyncio

from sqlalchemy import select, text

from serversherpa.access.resolver import AccessInfo
from serversherpa.db.engine import get_sessionmaker
from serversherpa.db.models import Container, Truck, TruckContainer
from serversherpa.trucks import bulk_import
from serversherpa.trucks.crates import current_truck, put_on_truck, set_crates
from tests.test_trucks_api import _staff_without

MAY_CHANGE = AccessInfo(perms={"trucks": {"add": True, "change": True}})


async def _seed(db, trucks, crates):
    """Trucks A, B, ... and crates 1, 2, ... with `crates` = the truck each starts on."""
    made = [Truck(name=f"Truck {'ABC'[i]}") for i in range(trucks)]
    boxes = [Container(name=f"Crate {i + 1}") for i in range(len(crates))]
    db.add_all([*made, *boxes])
    await db.flush()
    db.add_all([TruckContainer(truck_id=made[on].id, container_id=box.id)
                for box, on in zip(boxes, crates, strict=True) if on is not None])
    await db.commit()
    return [t.id for t in made], [b.id for b in boxes]


async def _on(db):
    return dict((await db.execute(
        select(Container.name, Truck.name)
        .join(TruckContainer, TruckContainer.container_id == Container.id)
        .join(Truck, Truck.id == TruckContainer.truck_id))).all())


async def _waiting(db, n):
    """Until `n` sessions wait for a lock."""
    async with asyncio.timeout(15):
        while await db.scalar(text(
                "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                "AND datname = current_database()")) < n:
            await db.rollback()            # pg_stat_activity is read once a transaction
            await asyncio.sleep(0.02)


async def test_a_second_load_waits_and_then_moves_the_crate(db):
    (a, b), (crate,) = await _seed(db, 2, [None])
    make = get_sessionmaker()
    async with make() as first, make() as second:
        assert await put_on_truck(first, await first.get(Truck, a), [crate]) == {}
        later = asyncio.create_task(put_on_truck(second, await second.get(Truck, b), [crate]))
        await _waiting(db, 1)
        await first.commit()
        moved = await later
        assert {i: t.id for i, t in moved.items()} == {crate: a}
        await second.commit()
    assert await _on(db) == {"Crate 1": "Truck B"}
    assert (await current_truck(db, crate)).id == b


async def test_the_last_of_two_full_lists_wins(db):
    """Two saves of one truck at once: the second replaces what the first left, not what was
    there when it was sent."""
    (a,), (_, two, three) = await _seed(db, 1, [0, None, None])
    make = get_sessionmaker()
    async with make() as first, make() as second:
        await set_crates(first, await first.get(Truck, a), [two])
        later = asyncio.create_task(set_crates(second, await second.get(Truck, a), [three]))
        await _waiting(db, 1)
        await first.commit()
        assert await later == ({two}, {})
        await second.commit()
    assert await _on(db) == {"Crate 3": "Truck A"}


async def test_a_crate_loaded_meanwhile_still_needs_change_to_move(client, db, seeded_user):
    """The crate is free when an add-only person sends their new truck, and on Truck A by the
    time the request gets it: the permission is decided on the second."""
    adder = await _staff_without(db, client, "trucks", "change", "adder@test.example.com")
    (a,), (crate,) = await _seed(db, 1, [None])
    async with get_sessionmaker()() as kiosk:
        await put_on_truck(kiosk, await kiosk.get(Truck, a), [crate])
        creating = asyncio.create_task(client.post("/trucks", headers=adder, json={
            "name": "Truck B", "container_ids": [str(crate)]}))
        await _waiting(db, 1)
        await kiosk.commit()
        resp = await creating
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"]["code"] == "crate_move_forbidden"
    assert await _on(db) == {"Crate 1": "Truck A"}


async def test_an_import_holds_no_truck_while_it_waits_for_a_crate(db, seeded_user):
    """A kiosk has crate 3 and is about to lock trucks A and C. The file's first row needs truck
    A, its second crate 3. Locking row by row, the import would hold A by the time it waits for
    crate 3, and the kiosk would wait for A."""
    actor = seeded_user.id
    (a, b, c), (_, _, three) = await _seed(db, 3, [0, None, 2])
    rows = bulk_import.number_json_rows([{"name": "Truck B", "containers": "Crate 1"},
                                         {"name": "Truck C", "containers": "Crate 2; Crate 3"}])
    make = get_sessionmaker()
    async with make() as kiosk, make() as upload:
        await kiosk.execute(select(Container.id).where(Container.id == three).with_for_update())
        importing = asyncio.create_task(bulk_import.commit_rows(
            upload, actor, rows, access=MAY_CHANGE, approved_updates={str(b), str(c)},
            source_label="t.csv"))
        await _waiting(db, 1)
        async with asyncio.timeout(10):
            await put_on_truck(kiosk, await kiosk.get(Truck, a), [three])
        await kiosk.commit()
        assert (await importing)["updated"] == 2
    assert await _on(db) == {"Crate 1": "Truck B", "Crate 2": "Truck C", "Crate 3": "Truck C"}


async def test_an_import_and_a_crate_loaded_as_it_starts(db, seeded_user):
    """A kiosk is loading crate 3 onto truck A when an import of truck A starts, and scans it a
    second time. The import, which does not name crate 3, holds A when it finds it there; asking
    for the crate then would wait for the second scan, which has it and waits for A."""
    actor = seeded_user.id
    (a,), (_, _, three) = await _seed(db, 1, [0, None, None])
    rows = bulk_import.number_json_rows([{"name": "Truck A", "containers": "Crate 1; Crate 2"}])
    make = get_sessionmaker()
    async with make() as kiosk, make() as again, make() as upload:
        await put_on_truck(kiosk, await kiosk.get(Truck, a), [three])
        importing = asyncio.create_task(bulk_import.commit_rows(
            upload, actor, rows, access=MAY_CHANGE, approved_updates={str(a)},
            source_label="t.csv"))
        await _waiting(db, 1)

        async def second_scan():
            await put_on_truck(again, await again.get(Truck, a), [three])
            await again.commit()

        scanning = asyncio.create_task(second_scan())
        await _waiting(db, 2)
        await kiosk.commit()
        async with asyncio.timeout(15):
            results = await asyncio.gather(importing, scanning, return_exceptions=True)
    assert [r for r in results if isinstance(r, Exception)] == []
    assert results[0]["updated"] == 1
    # crate 3 is on A or on nothing: whichever of the two got truck A last decides
    on = await _on(db)
    assert (on["Crate 1"], on["Crate 2"]) == ("Truck A", "Truck A")
