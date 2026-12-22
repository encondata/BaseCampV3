"""Whether a generated label still matches its server.

A label is out of date when a value it was printed from is different now: a
new rack, another RU, a new name, a moved date. That is worked out when
labels are read, from the values stored on the label
(`generated_labels.values`) and fresh ones built the way the runner builds
them (labels/generate/roster.py). Nothing that edits a server, a crate or a
move has to mark anything, and an edit that is undone makes the label right
again.

A label printed from an older version of its template is the version
check's business (the runner's skip and the preview), not this module's."""

import json
import uuid
from collections.abc import Callable, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.db.models import GeneratedLabel, Initiative, LabelTemplate
from serversherpa.labels.fields import FT_PREFIX
from serversherpa.labels.generate.roster import MoveInputs, load_move, load_roster, row_values
from serversherpa.labels.kiosk_templates import design_schema
from serversherpa.labels.tokens import TOKEN_RE

# What a scan writes (status_rules/catalog.py). Every scan changes one of
# these, so a label that prints one is never out of date because of it.
SCAN_FIELDS = frozenset({"asset_status", "roster_status", "location_detail",
                         "container_status"})


def values_differ(stored: dict[str, str], fresh: dict[str, str]) -> bool:
    """Whether any of a label's `stored` values is different in `fresh`.
    Only the stored keys count, and never SCAN_FIELDS. A From-To column the
    row no longer has is blank now; any other key missing now is ignored (a
    placeholder switched off since is not a change to the server)."""
    for key, was in stored.items():
        if key in SCAN_FIELDS:
            continue
        now = fresh.get(key, "" if key.startswith(FT_PREFIX) else was)
        if now != was:
            return True
    return False


def printed_from(template: LabelTemplate, version: int) -> Callable[[str], bool]:
    """Tells which values stored on a label that `template` printed at
    `version` the label was really printed from.

    A builder label stores only the fields its design places: all of them.
    An older template's label stores the whole placeholder catalog, so what
    counts is the tokens the template has, plus the whole location when it
    prints a part of one (generation_rules split it): a part the new rack
    does not have is unset, and only the whole shows the change.

    Once an older template has a newer version, the label does not say which
    tokens it had or which rules it printed under: every stored value counts
    except the ones the rules set, which can differ with no change to the
    server."""
    if design_schema(template) >= 2:
        return lambda key: True
    rules = template.generation_rules or {}
    parts = {f"{side}_raw": set(rules.get(side, {}).values())
             for side in ("source", "destination")}
    if version != template.version:
        by_rule = set(rules.get("length_limits", {})).union(*parts.values())
        return lambda key: key not in by_rule
    text = template.code if template.kind == "code" else json.dumps(template.design)
    tokens = set(TOKEN_RE.findall(text or ""))
    tokens |= {whole for whole, names in parts.items() if names & tokens}
    return tokens.__contains__


def is_out_of_date(stored: dict[str, str], fresh: dict[str, str],
                   printed: Callable[[str], bool]) -> bool:
    """`values_differ` over the values the label was printed from
    (`printed`, from `printed_from`)."""
    return values_differ({k: v for k, v in stored.items() if printed(k)}, fresh)


async def out_of_date_ids(db: AsyncSession, labels: Sequence[GeneratedLabel]) -> set[uuid.UUID]:
    """The ids of the `labels` whose server, crate or move has changed since
    they were generated. One roster query per move and entity kind, for the
    entities asked about only. A label with no move, or whose server or
    crate is no longer on the move (or is archived), is left out: there is
    nothing to compare it to."""
    groups: dict[tuple[uuid.UUID, str], list[GeneratedLabel]] = {}
    for label in labels:
        if label.initiative_id is not None:
            groups.setdefault((label.initiative_id, label.entity_type), []).append(label)
    if not groups:
        return set()

    templates = {t.id: t for t in await db.scalars(select(LabelTemplate).where(
        LabelTemplate.id.in_({label.template_id for label in labels})))}
    moves: dict[uuid.UUID, MoveInputs] = {}
    printed: dict[tuple[uuid.UUID, int], Callable[[str], bool]] = {}
    out: set[uuid.UUID] = set()
    for (initiative_id, entity_type), group in groups.items():
        if initiative_id not in moves:
            moves[initiative_id] = await load_move(
                db, await db.get(Initiative, initiative_id))
        rows = {row.entity_id: row for row in await load_roster(
            db, initiative_id, entity_type, {label.entity_id for label in group})}
        for label in group:
            row = rows.get(label.entity_id)
            if row is None:
                continue
            template = templates[label.template_id]
            key = (template.id, label.template_version)
            if key not in printed:
                printed[key] = printed_from(template, label.template_version)
            if is_out_of_date(label.values, row_values(template, row, moves[initiative_id]),
                              printed[key]):
                out.add(label.id)
    return out
