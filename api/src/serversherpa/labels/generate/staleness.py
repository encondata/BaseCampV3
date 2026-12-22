"""Whether a generated label still matches its server and its template.

A label is out of date when it was printed from an earlier version of its
template, or when a value it was printed from is different now: a new rack,
another RU, a new name, a moved date. That is worked out when labels are
read, from the version and the values stored on the label
(`generated_labels.values`) and fresh values built the way the runner
builds them (labels/generate/roster.py). Nothing that edits a server, a
crate, a move or a template has to mark anything, and an edit to a server
that is undone makes the label right again.

Values are compared only when the template's version is the label's own:
then the design, the tokens and the generation rules are the same too, and
a difference comes from the server, the crate or the move."""

import json
import uuid
from collections.abc import Callable, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.db.models import GeneratedLabel, Initiative, LabelTemplate
from serversherpa.labels.fields import FT_PREFIX, design_field_keys
from serversherpa.labels.generate.roster import MoveInputs, load_move, load_roster, row_values
from serversherpa.labels.generate.select import usable_template_ids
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


def printed_from(template: LabelTemplate) -> Callable[[dict[str, str]], dict[str, str]]:
    """Picks what `template` prints out of a label's values: the fields a
    builder design places, or the tokens an older template has (its label
    stores the whole placeholder catalog).

    Two kinds of value are left unset when a row has none, and print blank:
    a From-To column, and a part of the location (an older template's
    generation rules split it into named parts). They come out as ""."""
    if design_schema(template) >= 2:
        keys = design_field_keys(template.design)
        blank = {key for key in keys if key.startswith(FT_PREFIX)}
    else:
        text = template.code if template.kind == "code" else json.dumps(template.design)
        keys = set(TOKEN_RE.findall(text or ""))
        rules = template.generation_rules or {}
        blank = keys & {name for side in ("source", "destination")
                        for name in rules.get(side, {}).values()}
    return lambda values: {key: values.get(key, "") for key in keys
                           if key in values or key in blank}


def is_out_of_date(stored: dict[str, str], fresh: dict[str, str],
                   printed: Callable[[dict[str, str]], dict[str, str]]) -> bool:
    """`values_differ` over what the label prints (`printed`, from
    `printed_from`), for a label from its template's current version."""
    return values_differ(printed(stored), printed(fresh))


async def out_of_date_ids(db: AsyncSession, labels: Sequence[GeneratedLabel]) -> set[uuid.UUID]:
    """The ids of the `labels` that are from an earlier version of their
    template, or whose server, crate or move has changed since they were
    generated. One roster query per move and entity kind, for the entities
    asked about only.

    Left out, because generating again could not replace them: a label with
    no move, or whose server or crate is no longer on the move (or is
    archived), and one from an earlier version of a template no run can use
    for it any more (select.usable_template_ids, or it has another type or
    DPI now)."""
    groups: dict[tuple[uuid.UUID, str], list[GeneratedLabel]] = {}
    for label in labels:
        if label.initiative_id is not None:
            groups.setdefault((label.initiative_id, label.entity_type), []).append(label)
    if not groups:
        return set()

    templates = {t.id: t for t in await db.scalars(select(LabelTemplate).where(
        LabelTemplate.id.in_({label.template_id for label in labels})))}
    newer = {label.template_id for label in labels if label.template_id in templates
             and label.template_version != templates[label.template_id].version}
    usable = await usable_template_ids(db, newer) if newer else set()
    printed = {t.id: printed_from(t) for t in templates.values()}
    moves: dict[uuid.UUID, MoveInputs] = {}
    out: set[uuid.UUID] = set()
    for (initiative_id, entity_type), group in groups.items():
        if initiative_id not in moves:
            moves[initiative_id] = await load_move(
                db, await db.get(Initiative, initiative_id))
        rows = {row.entity_id: row for row in await load_roster(
            db, initiative_id, entity_type, {label.entity_id for label in group})}
        for label in group:
            row = rows.get(label.entity_id)
            template = templates.get(label.template_id)
            if row is None or template is None:     # None: deleted just now
                continue
            if label.template_version != template.version:
                if (template.id in usable and template.label_type == label.label_type
                        and template.dpi_key == label.dpi_key):
                    out.add(label.id)
            elif is_out_of_date(label.values, row_values(template, row, moves[initiative_id]),
                                printed[template.id]):
                out.add(label.id)
    return out
