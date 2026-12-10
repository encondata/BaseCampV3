"""Where an asset status may be picked: portal, kiosk web, kiosk app.

Each asset status carries a setting per surface: "yes", "no", or "dev"
(offered to developers only). This module is the one place that rule lives.
"""

import uuid
from typing import Literal

from sqlalchemy import select

from serversherpa.db.models import PersonRole, StatusValue
from serversherpa.db.ordering import natural

Surface = Literal["portal", "kiosk_web", "kiosk_app", "any"]
SURFACES: tuple[str, ...] = ("portal", "kiosk_web", "kiosk_app")
VALUES: tuple[str, ...] = ("yes", "no", "dev")
_KIOSK_SURFACES = ("kiosk_web", "kiosk_app")

_SUB_TYPE_SURFACE: dict[str, Surface] = {
    "web": "kiosk_web", "laptop": "kiosk_web", "pi": "kiosk_web",
    "android": "kiosk_app", "zebra": "kiosk_app", "ios": "kiosk_app",
}


def is_developer(actor) -> bool:
    return actor is not None and "developer" in actor.roles


async def person_is_developer(db, person_id: uuid.UUID | None) -> bool:
    """Whether the person holds a current "developer" role, for work that has no request
    actor (a report run is judged by the person who asked for it). None is not a developer."""
    if person_id is None:
        return False
    return await db.scalar(select(PersonRole.id).where(
        PersonRole.person_id == person_id, PersonRole.role == "developer",
        PersonRole.revoked_at.is_(None)).limit(1)) is not None


def effective_availability(row: StatusValue) -> dict[str, str]:
    """The stored settings, or the fallback for a row never given any."""
    if row.availability is not None:
        return row.availability
    value = "yes" if row.is_active else "no"
    return {s: value for s in SURFACES}


def _value_offered(value: str, developer: bool) -> bool:
    return value == "yes" or (value == "dev" and developer)


def offered(row: StatusValue, surface: Surface | None, developer: bool) -> bool:
    """surface "any": at least one surface offers it. None: both kiosk
    surfaces must (a kiosk of unknown kind)."""
    avail = effective_availability(row)
    if surface == "any":
        return any(_value_offered(avail[s], developer) for s in SURFACES)
    if surface is None:
        return all(_value_offered(avail[s], developer) for s in _KIOSK_SURFACES)
    return _value_offered(avail[surface], developer)


def derived_is_active(availability: dict[str, str]) -> bool:
    return any(v != "no" for v in availability.values())


def validate_availability(value: object) -> dict[str, str]:
    if not isinstance(value, dict) or set(value) != set(SURFACES):
        raise ValueError(f"availability needs exactly the keys {', '.join(SURFACES)}")
    for key, v in value.items():
        if v not in VALUES:
            raise ValueError(
                f"availability {key} must be one of {', '.join(VALUES)}")
    return dict(value)


def surface_for_sub_type(sub_type: str | None) -> Surface | None:
    return _SUB_TYPE_SURFACE.get(sub_type.lower()) if sub_type else None


async def pickable_asset_statuses(
        db, surface: Surface | None, developer: bool) -> list[StatusValue]:
    rows = await db.scalars(
        select(StatusValue).where(StatusValue.record_type == "asset")
        .order_by(StatusValue.sort_order, natural(StatusValue.label)))
    return [r for r in rows if offered(r, surface, developer)]


def includes_developer_only(
        rows: list[StatusValue], surface: Surface | None) -> bool:
    """True when some row is offered only because the caller is a developer."""
    return any(offered(r, surface, True) and not offered(r, surface, False)
               for r in rows)
