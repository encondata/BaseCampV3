"""Which truck a crate rides on. A crate (a container) is on one truck at most:
`truck_containers.container_id` is unique (migration 0139), and that counts every truck,
archived and finished ones too. Loading a crate that is on another truck moves it. The portal,
the truck import and the kiosk all load and unload through here, so they agree.

Locks, always in this order, so that no two of them wait for each other:

1. the crates to be loaded, by id. Two requests for one crate queue up here, and the second then
   reads where the first left it.
2. the trucks, by id: the ones being loaded or unloaded and those the crates come off.
3. the links, which only change while the truck they are on is locked.

A crate that only comes off a truck need not be in step 1: that truck's lock covers it. Nobody
may ask for a crate while holding a truck that others can see, unless they have that crate
already: someone else may have it and be waiting for the truck.

`lock_for_loading` takes 1 and 2. A caller that also changes a truck's own columns calls in here
first, because its UPDATE locks that truck and the next query sends it.

Like audit(), nothing here commits: the caller does."""

import uuid
from collections.abc import Collection, Iterable
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.access.resolver import AccessInfo
from serversherpa.db.models import Container, Truck, TruckContainer
from serversherpa.services.audit import audit


def _any(ids: Iterable[uuid.UUID]) -> sa.ColumnElement:
    """`column == _any(ids)`: one array parameter however many ids, so a long list stays under
    the driver's bind-parameter cap."""
    return sa.any_(sa.literal(list(ids), ARRAY(sa.Uuid)))


async def lock_for_loading(
    db: AsyncSession, container_ids: Collection[uuid.UUID], truck_ids: Collection[uuid.UUID],
) -> None:
    """Lock these crates, then these trucks and any other the crates are on, until the
    transaction ends. Nobody else can move the crates from here on."""
    await db.execute(sa.select(Container.id).where(Container.id == _any(container_ids))
                     .order_by(Container.id).with_for_update())
    on = await db.scalars(sa.select(TruckContainer.truck_id).where(
        TruckContainer.container_id == _any(container_ids)))
    await _lock_trucks(db, {*truck_ids, *on})


async def _lock_trucks(db: AsyncSession, truck_ids: Collection[uuid.UUID]) -> None:
    """The lock an UPDATE of the trucks would take, so location reports still come in."""
    await db.execute(sa.select(Truck.id).where(Truck.id == _any(truck_ids))
                     .order_by(Truck.id).with_for_update(key_share=True))


def may_move_crates(access: AccessInfo) -> bool:
    """Whether this person may take a crate off one truck to put it on another. That changes the
    truck it comes off, so it needs trucks:change, also where the rest of the request needs only
    trucks:add. Ask it about where the crates are once `lock_for_loading` holds them: before
    that, a free crate can still be loaded by someone else. (The kiosk does not ask: whoever may
    load a crate there may move it.)"""
    return access.can("trucks", "change")


async def trucks_of(
    db: AsyncSession, container_ids: Collection[uuid.UUID],
) -> dict[uuid.UUID, Truck]:
    """crate id -> the truck it is on. A crate on no truck is absent."""
    if not container_ids:
        return {}
    return dict((await db.execute(
        sa.select(TruckContainer.container_id, Truck)
        .join(Truck, Truck.id == TruckContainer.truck_id)
        .where(TruckContainer.container_id == _any(container_ids)))).tuples().all())


async def current_truck(db: AsyncSession, container_id: uuid.UUID) -> Truck | None:
    """The truck this crate is on, archived or not; None when it is on none."""
    return (await trucks_of(db, [container_id])).get(container_id)


async def crates_on(
    db: AsyncSession, truck_ids: Collection[uuid.UUID],
) -> dict[uuid.UUID, dict[uuid.UUID, str]]:
    """truck id -> {crate id: crate name}. A truck with no crates is absent."""
    out: dict[uuid.UUID, dict[uuid.UUID, str]] = {}
    if not truck_ids:
        return out
    for truck_id, container_id, name in await db.execute(
            sa.select(TruckContainer.truck_id, Container.id, Container.name)
            .join(Container, Container.id == TruckContainer.container_id)
            .where(TruckContainer.truck_id == _any(truck_ids))):
        out.setdefault(truck_id, {})[container_id] = name
    return out


async def put_on_truck(
    db: AsyncSession, truck: Truck, container_ids: Iterable[uuid.UUID],
) -> dict[uuid.UUID, Truck]:
    """Put each crate on `truck`, off whatever truck it was on. Returns, for each crate that came
    off another truck, that truck; pass it to `audit_taken_off`. A crate already on `truck` is
    left alone. Sets `updated_at` on every truck it changed."""
    ids = set(container_ids)
    if not ids:
        return {}
    await lock_for_loading(db, ids, [truck.id])
    on = await trucks_of(db, ids)
    moved = {i: other for i, other in on.items() if other.id != truck.id}
    new = [i for i in ids if i not in on or i in moved]
    if not new:
        return {}
    if moved:
        await db.execute(sa.delete(TruckContainer)
                         .where(TruckContainer.container_id == _any(moved))
                         .execution_options(synchronize_session=False))
    await db.execute(sa.insert(TruckContainer),
                     [{"truck_id": truck.id, "container_id": i} for i in new])
    now = datetime.now(UTC)
    for changed in (truck, *moved.values()):
        changed.updated_at = now
    return moved


async def take_off_truck(
    db: AsyncSession, truck: Truck, container_ids: Collection[uuid.UUID],
) -> None:
    """Take these crates off `truck`; one that is not on it is left alone. Sets its
    `updated_at`. Only the truck is locked here: whoever moves one of its crates elsewhere needs
    that lock too."""
    await _lock_trucks(db, [truck.id])
    await db.execute(
        sa.delete(TruckContainer).where(TruckContainer.truck_id == truck.id,
                                        TruckContainer.container_id == _any(container_ids))
        .execution_options(synchronize_session=False))
    truck.updated_at = datetime.now(UTC)


async def set_crates(
    db: AsyncSession, truck: Truck, container_ids: Iterable[uuid.UUID],
) -> tuple[set[uuid.UUID], dict[uuid.UUID, Truck]]:
    """Make these the crates on `truck`: the others come off it, and those on another truck come
    off that one. Returns the ids of the crates it had, and what `put_on_truck` returns. Nothing
    changes when it has exactly these already."""
    want = set(container_ids)
    await lock_for_loading(db, want, [truck.id])
    had = set((await crates_on(db, [truck.id])).get(truck.id, {}))
    if had - want:
        await take_off_truck(db, truck, had - want)
    return had, await put_on_truck(db, truck, want - had)


async def audit_taken_off(
    db: AsyncSession, actor_id: uuid.UUID, moved: dict[uuid.UUID, Truck], *, via: str,
) -> None:
    """One audit row for each truck that crates in `moved` (from `put_on_truck`) came off: its
    crates before and after, as full lists of names, in the words the truck import uses. `via`
    is what moved them ("portal", "kiosk", "import"), kept as `source` for the shipment feed.
    Call it once every crate is where it belongs: "after" is what is on the truck now."""
    if not moved:
        return
    trucks = {truck.id: truck for truck in moved.values()}
    left = await crates_on(db, trucks)
    names = dict((await db.execute(sa.select(Container.id, Container.name).where(
        Container.id == _any(moved)))).tuples().all())
    for truck_id in trucks:
        after = sorted(left.get(truck_id, {}).values())
        gone = [names[i] for i, truck in moved.items() if truck.id == truck_id]
        audit(db, actor_id=actor_id, entity_type="truck", entity_id=str(truck_id),
              action="update",
              changes={"containers": {"from": sorted([*after, *gone]), "to": after},
                       "source": {"from": None, "to": via}})
