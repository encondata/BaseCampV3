"""Station keys (RFID, Label, Time Clock and Dock Stations): a per-device secret an
unattended laptop kiosk uses to call the station routes as itself. RFID, Label and
Dock Stations upload scans with it; a Time Clock key is refused there
(deps.station_device scopes each route by station type). Only the sha256 is stored;
the raw key is returned once, at issue, and never logged or audited. Spec §3.

Callers commit; audit rows ride the caller's transaction."""

import hashlib
import hmac
import secrets
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.db.models import Device
from serversherpa.services.audit import audit

TIMECLOCK = "timeclock"
DOCK = "dock"
# every laptop station type that may hold a station key
STATION_TYPES: tuple[str, ...] = ("rfid", "label", TIMECLOCK, DOCK)
# the station types the scan-upload routes (sync, scans, heartbeat, sounds) serve
UPLOAD_STATION_TYPES: tuple[str, ...] = ("rfid", "label", DOCK)
# the laptop stations with a paired reader: they alone send reader telemetry and read the
# client assets and sounds that feed the off-move alarm
READER_STATION_TYPES: tuple[str, ...] = ("rfid", DOCK)
# kiosk sub_types that may hold a Time Clock key besides the laptop (every
# station type); RFID, Label and Dock Stations stay laptop-only
TIMECLOCK_SUB_TYPES: tuple[str, ...] = ("android", "zebra", "ios")


def station_sub_type_ok(device: Device) -> bool:
    """Whether the kiosk's platform may hold a key for its station type: a
    laptop for any station type; an Android, Zebra or iOS kiosk only as a
    Time Clock Station. Says nothing of the station type itself."""
    return (device.sub_type == "laptop"
            or (device.sub_type in TIMECLOCK_SUB_TYPES
                and device.station_type == TIMECLOCK))


def lost_its_move(device: Device) -> bool:
    """True for a key issued under a move password whose move is gone (deleting
    the move empties station_key_initiative_id). On a Time Clock Station that
    would pass for a key with no move, which a move-password session may never
    issue, so the key counts as revoked."""
    return (device.station_key_issued_via == "move_password"
            and device.station_key_initiative_id is None)


def _hash(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode()).hexdigest()


async def issue(db: AsyncSession, device: Device, *,
                actor_id: uuid.UUID | None, via: str) -> str:
    """Mint a new key for `device`, replacing any old one. The key covers
    only the device's current setup move."""
    raw = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    device.station_key_hash = _hash(raw)
    device.station_key_initiative_id = device.current_initiative_id
    device.station_key_issued_at = now
    device.station_key_issued_by = actor_id
    device.station_key_issued_via = via
    device.updated_at = now
    audit(db, actor_id=actor_id, entity_type="device", entity_id=str(device.id),
          action="station_key_issue",
          changes={"initiative_id": (str(device.current_initiative_id)
                                     if device.current_initiative_id else None),
                   "via": via})
    await db.flush()
    return raw


async def revoke(db: AsyncSession, device: Device, *,
                 actor_id: uuid.UUID | None, reason: str) -> bool:
    """Clear the key and the move it covered. Returns whether a key existed; an
    audit row is written only then."""
    if device.station_key_hash is None:
        return False
    device.station_key_hash = None
    device.station_key_initiative_id = None
    device.station_key_issued_at = None
    device.station_key_issued_by = None
    device.station_key_issued_via = None
    device.updated_at = datetime.now(UTC)
    audit(db, actor_id=actor_id, entity_type="device", entity_id=str(device.id),
          action="station_key_revoke", changes={"reason": reason})
    return True


async def verify(db: AsyncSession, serial: str, raw_key: str) -> Device | None:
    """The kiosk Device for `serial` when `raw_key` matches its key and the
    device is still a station (any STATION_TYPES) on a platform that may hold
    that key (station_sub_type_ok), else None (no device, not a kiosk, no key,
    a wrong key, no longer a station, or a move-password key that lost_its_move).
    Which routes a type may call is deps.station_device's job. Eligibility
    is checked only after the hash matches. Registration is not checked here;
    deps.station_device refuses a lapsed one with a 403 that keeps the key."""
    device = await db.scalar(select(Device).where(Device.serial == serial))
    if device is None or device.device_type != "kiosk" or not device.station_key_hash:
        return None
    if not hmac.compare_digest(_hash(raw_key), device.station_key_hash):
        return None
    if not station_sub_type_ok(device) or device.station_type not in STATION_TYPES:
        return None
    if lost_its_move(device):
        return None
    return device
