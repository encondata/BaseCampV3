"""Evaluation context for one processed scan: the scan row plus the
matched entity and the initiative it acts in: for an asset match the
pair (initiative_asset and initiative) of the move the scan names, else
the in-progress one; for an off-move
sighting, of an asset, a container or a person, the move the station
uploaded it for (initiative alone, None when it named none).
For asset matches, container is the asset's containing container; for
container matches, it is the matched container.
Dotted keys resolve leniently — a missing entity yields None so
conditions on absent context evaluate per-operator instead of raising.

`happened_at` is when the scan happened (status_rules/recency.py): what an
action compares with the time already on the thing it writes, and what it
leaves there. `replay` is True while a reprocess job runs the scan again; the
comparison is then off.

`rule_id` / `rule_name` name the rule whose actions are running; the
engine sets them before each rule's actions run (None outside the engine,
e.g. a context built by hand), so an action can say which rule it acts for."""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any


@dataclass
class Context:
    scan: Any
    happened_at: datetime
    asset: Any = None
    container: Any = None
    person: Any = None
    initiative_asset: Any = None
    initiative: Any = None
    # True when the move came from scan.initiative_id (the scan names its
    # move): initiative_asset None then means the asset is not on it.
    scan_named_move: bool = False
    replay: bool = False
    rule_id: uuid.UUID | None = None
    rule_name: str | None = None

    def get(self, dotted: str) -> Any:
        entity_key, _, attr = dotted.partition(".")
        entity = getattr(self, entity_key, None)
        if entity is None or not attr:
            return None
        return getattr(entity, attr, None)
