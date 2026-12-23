"""Generate Labels — the package behind `label-worker`.

`values` builds the per-asset or per-container placeholder catalog (+ a
template's generation_rules); `roster` loads a move's assets or
containers and builds the values a template prints for one of them;
`select` resolves the active template for a label type/site; `engine`
renders one label (code or design kind) and reports unknown tokens;
`staleness` tells which stored labels no longer match their server or
their template;
`runner` drives one queued run end to end, walking whichever roster
(assets or containers) the run's label types call for; `jobs` is the
run-table queue (claim/requeue, same shape as reports/jobs.py); `refresh`
makes new labels for assets whose location was updated, outside any run
(its own queue, filled by the edits); `worker` is the `serversherpa
label-worker` process loop over both queues.

`enqueue_run` is the single entry point any surface (the future API
route, other packages) uses to queue a run — it owns label-type and DPI
validation (an ID badge, `fields.PERSON_LABEL_TYPES`, never generates: it
describes a person, not a roster row), the one-active-run-per-initiative
rule, and (per-type template overrides) validating that each override key
is one of the run's own label types and each value an active template of
that same type that prints at the run's DPI, so every caller gets the
same behavior. The runner honors an override over `select.select_template`'s
auto-match, falling back to "no template" if the override was
deactivated between enqueue and processing."""

import uuid
from collections.abc import Sequence

# aliased: this package has a `select` SUBMODULE (generate/select.py), and
# once anything imports `serversherpa.labels.generate.select`, Python sets
# a same-named `select` attribute on THIS package's namespace — which is
# this very module's globals — clobbering a plain `from sqlalchemy import
# select` here. See labels/generate/select.py.
from sqlalchemy import select as sa_select
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.db.models import LabelGenerationRun, LabelTemplate, LabelVocab
from serversherpa.labels.fields import PERSON_LABEL_TYPES

ACTIVE_STATUSES = ("queued", "running")


# Which entity kind a label type describes — the server's copy, and the one
# `generated_labels.entity_type` and the runner's roster both come from.
#
# ⚠ There is a SECOND copy: `CONTAINER_LABEL_TYPES` in
# `portal/src/lib/labels.ts` (behind `isContainerLabelType`), which Print
# Labels uses to decide whether to show the container roster or the asset
# roster and Generate Labels uses to count them. A new container-shaped
# label type must be added to BOTH or the page will offer the ASSET roster
# for a type whose labels are keyed by container id. Never edit one alone.
# A THIRD copy, `CONTAINER_LABEL_TYPES` in labels/fields.py (pure, so it
# can't import this module), picks the label builder's field groups; a test
# in tests/test_label_fields.py keeps it equal to this one.
ENTITY_FOR_TYPE: dict[str, str] = {"container": "container",
                                   "container_info": "container"}


def entity_for_type(label_type: str) -> str:
    """'container' for the container label types, 'asset' for everything
    else — an unknown type is an asset label, matching how every type
    behaved before container types existed."""
    return ENTITY_FOR_TYPE.get(label_type, "asset")


class InvalidLabelTypes(ValueError):
    """One or more requested label types are not active `type` vocab
    keys, or are an ID badge (PERSON_LABEL_TYPES), which never generates
    (or the list was empty). `problems` are the offending keys, sorted —
    an empty list means the request had no types at all."""

    def __init__(self, problems: list[str]):
        super().__init__(
            "no label types provided" if not problems
            else f"unknown or inactive label types: {', '.join(problems)}")
        self.problems = problems


class InvalidDpi(ValueError):
    """The run's `dpi_key` is not an active `dpi` vocab key."""

    def __init__(self, dpi_key: str):
        super().__init__(f"unknown or inactive DPI: {dpi_key}")
        self.dpi_key = dpi_key


class InvalidTemplates(ValueError):
    """One or more `template_overrides` entries are unusable: the key
    isn't one of the run's own label types, the template id doesn't
    exist or isn't active, it exists but is a different type's
    template, it is a label builder parent (which never prints — its DPI
    children do), or it prints at another DPI than the run's. `problems`
    are human-readable, one per offending entry, e.g. "front: template
    <id> is not active"."""

    def __init__(self, problems: list[str]):
        super().__init__(f"invalid template overrides: {', '.join(problems)}")
        self.problems = problems


class RunActive(Exception):
    """The initiative already has a queued/running run — `run_id` is that
    run so the caller can link to it (409 in the future API route)."""

    def __init__(self, run_id: uuid.UUID):
        super().__init__(f"a run is already active for this initiative: {run_id}")
        self.run_id = run_id


async def _validated_template_overrides(
    db: AsyncSession, template_overrides: dict[str, str] | None, requested: list[str],
    dpi_key: str,
) -> dict[str, str]:
    """Every key must be one of the run's own `requested` label types,
    and every value a template id that exists, is active, whose
    `label_type` matches the key it's filed under, and that prints at the
    run's `dpi_key`. Returns the overrides with values normalized to plain
    uuid text, ready to store on the run — the runner reads them back with
    `uuid.UUID(...)`."""
    if not template_overrides:
        return {}

    problems: list[str] = []
    parsed: dict[str, uuid.UUID] = {}
    for label_type, raw_id in template_overrides.items():
        if label_type not in requested:
            problems.append(f"{label_type}: not one of the run's label types")
            continue
        try:
            parsed[label_type] = uuid.UUID(str(raw_id))
        except (ValueError, AttributeError, TypeError):
            problems.append(f"{label_type}: template {raw_id} is not active")

    if parsed:
        rows = (await db.execute(
            sa_select(LabelTemplate).where(LabelTemplate.id.in_(parsed.values())))).scalars()
        by_id = {row.id: row for row in rows}
    else:
        by_id = {}

    validated: dict[str, str] = {}
    for label_type, template_id in parsed.items():
        found = by_id.get(template_id)
        if found is None or not found.is_active:
            problems.append(f"{label_type}: template {template_id} is not active")
        elif found.label_type != label_type:
            problems.append(f"{label_type}: template is a '{found.label_type}' template")
        elif found.is_tree_parent:
            problems.append(f"{label_type}: pick one of the template's DPI versions")
        elif found.dpi_key != dpi_key:
            problems.append(
                f"{label_type}: template prints at {found.dpi_key} DPI, not {dpi_key}")
        else:
            validated[label_type] = str(template_id)

    if problems:
        raise InvalidTemplates(problems)
    return validated


async def enqueue_run(
    db: AsyncSession, *, initiative_id: uuid.UUID, label_types: Sequence[str],
    regenerate_existing: bool, requested_by: uuid.UUID, notify: bool,
    template_overrides: dict[str, str] | None = None, dpi_key: str = "300",
) -> LabelGenerationRun:
    requested = list(dict.fromkeys(label_types))          # de-dupe, keep order
    if not requested:
        raise InvalidLabelTypes([])
    active_keys = set((await db.execute(
        sa_select(LabelVocab.key).where(LabelVocab.kind == "type",
                                     LabelVocab.key.in_(requested),
                                     LabelVocab.is_active == True))).scalars())  # noqa: E712
    problems = sorted((set(requested) - active_keys) | (set(requested) & set(PERSON_LABEL_TYPES)))
    if problems:
        raise InvalidLabelTypes(problems)

    dpi_known = await db.scalar(sa_select(LabelVocab.key).where(
        LabelVocab.kind == "dpi", LabelVocab.key == dpi_key, LabelVocab.is_active.is_(True)))
    if dpi_known is None:
        raise InvalidDpi(dpi_key)

    validated_overrides = await _validated_template_overrides(
        db, template_overrides, requested, dpi_key)

    existing = await db.scalar(
        sa_select(LabelGenerationRun).where(
            LabelGenerationRun.initiative_id == initiative_id,
            LabelGenerationRun.status.in_(ACTIVE_STATUSES)))
    if existing is not None:
        raise RunActive(existing.id)

    run = LabelGenerationRun(
        initiative_id=initiative_id, label_types=requested,
        regenerate_existing=regenerate_existing, requested_by=requested_by,
        notify=notify, status="queued", template_overrides=validated_overrides,
        dpi_key=dpi_key)
    db.add(run)
    await db.commit()
    return run
