"""Reading the record an updated From-To leaves on a roster row
(`initiative_assets.ft_changes`)."""

from serversherpa.racks.recheck import RESETTABLE


def is_flagged(changes: dict | None) -> bool:
    """True when the asset had progressed past the placement statuses at the
    time of the update, so someone has to look at it."""
    return changes is not None and changes["status"] not in RESETTABLE
