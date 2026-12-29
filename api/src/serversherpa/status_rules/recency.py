"""An older scan never overwrites a newer status or location.

Kiosks queue scans while offline and send them late, and the scan worker takes
scans in the order they arrive. So each thing a scan can change keeps when
what it says now became true (migration 0138): `status_at` on the asset, the
roster row and the container, and `location_at` on the asset for its site and
location text together. A rule action whose scan happened before that writes
nothing and is logged with OLDER_REASON (status_rules/catalog.py); equal times
apply. NULL means unknown and refuses nothing.

Who dates them:
- a rule action, with the time the scan happened (`happened_at`);
- a person's edit and a bulk update, with the time it was made, and only for
  what it changes.
New rows are left NULL. A From-To list uploaded again dates nothing: it never
writes the status of a row already on the move (imports/move_assets.py). The
placement statuses are not dated either (racks/recheck.py): they only restate
rows no scan has moved on yet, so a late scan still counts.

No time is ever later than now, or one kiosk with a fast clock would block
every scan until its date passed."""

from datetime import datetime

from serversherpa.db.models import ProcessedScan

OLDER_REASON = "older_than_current"
# the asset columns `location_at` dates
LOCATION_FIELDS = frozenset({"site_id", "location_detail"})


def happened_at(scan: ProcessedScan, received_at: datetime | None = None) -> datetime:
    """When the scan was taken, but never after it reached the server:
    `received_at`, or when it was processed if that isn't given."""
    return min(scan.scanned_at, received_at or scan.processed_at)


def is_older(at: datetime, stamped: datetime | None) -> bool:
    """Whether `at` is before the known time `stamped`."""
    return stamped is not None and at < stamped
