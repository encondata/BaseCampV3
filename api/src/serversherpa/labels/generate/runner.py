"""process_run(db, run, *, sessionmaker) — drives one claimed run through
every requested label type and every row on that type's roster.

Which roster a type walks comes from `entity_for_type`: a container type
walks the initiative's live containers and stamps entity_type
"container", every other type walks the asset roster and stamps "asset".
A run may mix the two, so `total` is the SUM of each type's own roster
length, never len(roster) * len(label_types).

Port of V2's `process_label_generation_job` (portal_routes.py), with the
deliberate differences the design spec calls out: a missing template
fails only that label type (V2 failed the whole job); unknown tokens are
counted in `error_summary` instead of silently blanking (see
labels/generate/engine.py); labels land in `generated_labels` instead of
JSON on the roster row.

A run prints at one DPI (`run.dpi_key`): it uses only templates at that
DPI and its labels replace only that DPI's labels — each DPI keeps its own
`generated_labels` row per entity and type. A label builder template (a
schema 2 design) prints through its child at the run's DPI, from the field
values labels/fields.py `field_values` computes on the kiosk sync's row
shape (labels/generate/payloads.py), the text the laptop edge prints; an
older template keeps the placeholder catalog (`values_for_row`). Both come
from labels/generate/roster.py `row_values`.

Unless the run regenerates existing labels, a row's label is skipped when
its template, the template's version and the values it was printed from are
all the same as now; anything else is generated again. The roster is read
once, at the start of the run. A server edited while the run is going gets
a label from the values the run read, and that label is stored with those
same values, so reading it (labels/generate/staleness.py) says it is out of
date and the next run replaces it. A refresh after a location update
(labels/generate/refresh.py) leaves an initiative alone while it has a run
going, and a run first waits for a refresh already in progress
(jobs.lock_labels): the two never write one initiative's labels at once.

Per type, `run.template_overrides` (validated by `enqueue_run`) wins
over `select.select_template`'s auto-match. If the override template
was deactivated between enqueue and processing (or no longer prints at
the run's DPI), the type falls back to "no template" (same
`no_template:{type}` error rows as a type with no auto-match at all)
rather than silently reverting to the auto-match the operator overrode.

Session discipline: everything the loop needs from `run` (initiative_id,
label_types, regenerate_existing, dpi_key) is read ONCE into plain locals up
front, and `run`'s ORM attributes are only ever written right before a
commit (the batch boundary, or the terminal write), after the batch's labels.

Labels are rendered one by one (`_render_one`, no database) and written a
batch at a time, always before the commit that counts them. The write is the
only per-label work that can fail at the DB level. A batch is one statement
inside a SAVEPOINT (`_upsert_labels`); when the database refuses it, only
that statement is rolled back and the batch is written one label at a time,
each in a SAVEPOINT of its own, so a bad label costs only itself
(`_write_labels`). `generated` counts a label once it is written, never when
it is rendered: an earlier version rolled back the whole session and lost
labels it had already counted. See test_runner_db_failure_on_one_asset_does_
not_lose_other_writes_in_batch for the regression proof."""

import logging
import uuid
from collections.abc import Callable, Collection, Sequence
from datetime import UTC, datetime
from typing import NamedTuple

from sqlalchemy import literal_column, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.db.models import (
    GeneratedLabel, Initiative, LabelGenerationRun, LabelTemplate, LabelVocab,
)
from serversherpa.labels.fields import FT_PREFIX, design_field_keys
from serversherpa.labels.generate import entity_for_type
from serversherpa.labels.generate.engine import render_label
from serversherpa.labels.generate.jobs import lock_labels
from serversherpa.labels.generate.roster import MoveInputs, load_move, load_roster, row_values
from serversherpa.labels.generate.select import select_template
from serversherpa.labels.generate.staleness import is_out_of_date, printed_from
from serversherpa.labels.generate.values import ContainerRow
from serversherpa.labels.kiosk_templates import design_schema
from serversherpa.notifications.inbox import notify

logger = logging.getLogger("serversherpa.labels.generate.runner")

BATCH_SIZE = 200
ERROR_DETAILS_MAX = 50
ERROR_MESSAGE_MAX = 500
ERROR_MAX = 2000
NIL_UUID = uuid.UUID("00000000-0000-0000-0000-000000000000")
# The same sentinel rendered verbatim into SQL (see _upsert_labels).
NIL_UUID_SQL = literal_column(f"'{NIL_UUID}'::uuid")


def _record_error(details: list[dict], *, item: str, label_type: str, kind: str,
                  message: str, at: int | None = None) -> None:
    """Add an error row, at the end or before the row at index `at`; only
    the first ERROR_DETAILS_MAX are kept."""
    details.insert(len(details) if at is None else at, {
        "item": item, "label_type": label_type, "type": kind,
        "message": message[:ERROR_MESSAGE_MAX]})
    del details[ERROR_DETAILS_MAX:]


def _tag_error(error_summary: dict[str, int], error_details: list[dict], *,
               item: str, label_type: str, exc: Exception, at: int | None = None) -> None:
    cls = type(exc).__name__
    error_summary[cls] = error_summary.get(cls, 0) + 1
    _record_error(error_details, item=item, label_type=label_type, kind=cls, message=str(exc),
                  at=at)


def _connection_lost(exc: Exception) -> bool:
    """The database went away (a restart), which is no fault of the label
    being written: nothing more can be done in this transaction."""
    return isinstance(exc, DBAPIError) and exc.connection_invalidated


def _item_label(row) -> str:
    """What the run's progress and error rows call this item."""
    if isinstance(row, ContainerRow):
        return row.name or str(row.legacy_id or "unknown")
    if row.serial_number:
        return row.serial_number
    return str(row.legacy_id) if row.legacy_id is not None else "unknown"


class _Existing(NamedTuple):
    """The label a roster row already has, for the skip check."""

    template_id: uuid.UUID
    template_version: int
    stale: bool
    values: dict[str, str]


async def _load_existing_for_type(
    db: AsyncSession, initiative_id: uuid.UUID, label_type: str,
    *, entity_type: str, dpi_key: str, entity_ids: Collection[uuid.UUID] | None = None,
) -> dict[uuid.UUID, _Existing]:
    """One query per label type instead of one SELECT per row: every
    current `generated_labels` row for this (initiative, entity kind,
    type, DPI), or only its `entity_ids`, keyed by entity_id — everything
    `_render_one` needs to decide skip vs regenerate. Labels still waiting to
    be written when this is read are of other types, so none is missing."""
    query = select(
        GeneratedLabel.entity_id, GeneratedLabel.template_id,
        GeneratedLabel.template_version, GeneratedLabel.stale, GeneratedLabel.values,
    ).where(GeneratedLabel.entity_type == entity_type,
            GeneratedLabel.initiative_id == initiative_id,
            GeneratedLabel.label_type == label_type,
            GeneratedLabel.dpi_key == dpi_key)
    if entity_ids is not None:
        query = query.where(GeneratedLabel.entity_id.in_(entity_ids))
    rows = (await db.execute(query)).all()
    return {entity_id: _Existing(*label) for entity_id, *label in rows}


def _prints_at(template: LabelTemplate | None, dpi_key: str) -> bool:
    """Whether labels can be generated from `template` at `dpi_key`: it is
    still active, it prints itself (a label builder parent never does, its
    DPI children do) and it prints at that DPI."""
    return (template is not None and template.is_active and not template.is_tree_parent
            and template.dpi_key == dpi_key)


class _PrintSetup(NamedTuple):
    """What `_render_one` needs of a template besides the template."""

    printed: Callable[[dict[str, str]], dict[str, str]]     # staleness.printed_from
    size_meta: dict
    dpi_meta: dict


async def _print_setup(db: AsyncSession, template: LabelTemplate) -> _PrintSetup:
    size_row = await db.get(LabelVocab, ("size", template.size_key))
    dpi_row = await db.get(LabelVocab, ("dpi", template.dpi_key))
    return _PrintSetup(printed=printed_from(template),
                       size_meta=size_row.meta if size_row else {},
                       dpi_meta=dpi_row.meta if dpi_row else {})


class _PendingLabel(NamedTuple):
    """A rendered label, waiting to be written with its batch."""

    item: str
    fields: dict            # its `generated_labels` columns
    error_at: int           # where its error row goes, if the database refuses it


def _render_one(
    *, initiative_id: uuid.UUID, run_id: uuid.UUID | None,
    regenerate_existing: bool, row, item: str, label_type: str, entity_type: str,
    template: LabelTemplate, setup: _PrintSetup,
    move: MoveInputs, seen_unknown: set[str],
    error_summary: dict[str, int], error_details: list[dict],
    existing_by_entity: dict[uuid.UUID, _Existing],
) -> _PendingLabel | str:
    """Render (or skip) one roster row's label for one type, for a run or
    (`run_id` None) a refresh, labels/generate/refresh.py. Returns the label,
    for `_write_pending`, or 'skipped' or 'error' — errors are recorded onto
    error_summary/error_details here so the caller stays a flat counter
    bump. A label is skipped only when its template, the template's version
    and the values it was printed from (`setup.printed`, see
    staleness.printed_from) are all still the same. The skip check is a
    plain dict lookup, not a query: nothing here touches the database."""
    existing = existing_by_entity.get(row.entity_id)
    try:
        values = row_values(template, row, move)
        if (existing is not None and not regenerate_existing
                and existing.template_id == template.id
                and existing.template_version == template.version
                and not existing.stale
                and not is_out_of_date(existing.values, values, setup.printed)):
            return "skipped"

        code, unknown = render_label(template, values, size_meta=setup.size_meta,
                                     dpi_meta=setup.dpi_meta,
                                     language_key=template.language_key)
        if design_schema(template) >= 2:
            # a builder label keeps only the fields its design places; a
            # From-To column this row does not have printed blank
            values = {k: values.get(k, "") for k in design_field_keys(template.design)
                      if k in values or k.startswith(FT_PREFIX)}
    except Exception as exc:
        _tag_error(error_summary, error_details, item=item, label_type=label_type, exc=exc)
        return "error"

    for tok in unknown:
        uk = f"unknown_token:{tok}"
        if uk not in seen_unknown:
            seen_unknown.add(uk)
            error_summary[uk] = 1

    return _PendingLabel(item=item, error_at=len(error_details), fields=dict(
        entity_type=entity_type, entity_id=row.entity_id, initiative_id=initiative_id,
        label_type=label_type, template_id=template.id, template_version=template.version,
        language_key=template.language_key, dpi_key=template.dpi_key,
        size_key=template.size_key, code=code, values=values, run_id=run_id,
        generated_at=datetime.now(UTC), stale=False))


async def _upsert_labels(db: AsyncSession, labels: Sequence[_PendingLabel]) -> None:
    """Write the labels in one statement, all or none of them."""
    stmt = pg_insert(GeneratedLabel).values([label.fields for label in labels])
    settable = {k: stmt.excluded[k] for k in labels[0].fields
                if k not in ("entity_type", "entity_id", "initiative_id", "label_type",
                             "dpi_key")}
    stmt = stmt.on_conflict_do_update(
        index_elements=[GeneratedLabel.entity_type, GeneratedLabel.entity_id,
                        # Inline literal, NOT a bind parameter: Postgres infers the
                        # ON CONFLICT target at plan time, and once asyncpg's prepared
                        # statement flips to a generic plan (after 5 executions) a
                        # parameter no longer folds to the index's constant — the
                        # 6th label of every run then failed with "no unique or
                        # exclusion constraint matching the ON CONFLICT specification".
                        func.coalesce(GeneratedLabel.initiative_id, NIL_UUID_SQL),
                        GeneratedLabel.label_type, GeneratedLabel.dpi_key],
        set_=settable)
    async with db.begin_nested():        # SAVEPOINT: a failure here rolls back
        await db.execute(stmt)            # only this statement, not the transaction


async def _write_labels(
    db: AsyncSession, pending: Sequence[_PendingLabel],
) -> list[tuple[_PendingLabel, Exception]]:
    """Write the waiting labels in one statement or, when the database
    refuses it, one at a time. Returns the labels it refused, each with its
    error. A lost connection is raised: it has cost the whole transaction."""
    try:
        await _upsert_labels(db, pending)
        return []
    except Exception as exc:
        if _connection_lost(exc):
            raise
        # only the type: the error's text has the SQL and the labels' values
        logger.warning("the database refused a batch of %d label(s) (%s), "
                       "writing them one at a time", len(pending), type(exc).__name__)
    refused = []
    for label in pending:
        try:
            await _upsert_labels(db, [label])
        except Exception as exc:
            if _connection_lost(exc):
                raise
            refused.append((label, exc))
    return refused


async def _write_pending(
    db: AsyncSession, pending: list[_PendingLabel], *,
    error_summary: dict[str, int], error_details: list[dict],
) -> tuple[int, int]:
    """Write the waiting labels and empty the list; the caller commits.
    Returns how many were generated and how many the database refused, which
    are recorded as errors."""
    if not pending:
        return 0, 0
    refused = await _write_labels(db, pending)
    # Each error row goes where it would be had the label been written right
    # after it was rendered. Last one first, so the earlier places still hold.
    for label, exc in reversed(refused):
        _tag_error(error_summary, error_details, item=label.item,
                   label_type=label.fields["label_type"], exc=exc, at=label.error_at)
    generated = len(pending) - len(refused)
    pending.clear()
    return generated, len(refused)


async def _cancel_requested(db: AsyncSession, run_id: uuid.UUID) -> bool:
    """A fresh column-select — never satisfied from the identity map — so
    a second session's `cancel_requested` write (committed between our
    batches) is actually seen."""
    return bool(await db.scalar(
        select(LabelGenerationRun.cancel_requested).where(LabelGenerationRun.id == run_id)))


async def _notify(sessionmaker, run_id: uuid.UUID) -> None:
    try:
        async with sessionmaker() as nb:
            run = await nb.get(LabelGenerationRun, run_id)
            if run is None or not run.notify:
                return
            if run.status == "canceled":
                # a user-requested cancel is not a failure — sending
                # `labels_failed` ("Label generation failed" / body
                # "Canceled") would read as an error report for something
                # the user themselves stopped. Send nothing, same as V2
                # gave no completion alert for a cancel.
                return
            initiative = await nb.get(Initiative, run.initiative_id)
            initiative_name = initiative.name if initiative else "?"
            link = f"/labels/generate?run={run_id}"
            payload = {"run_id": str(run_id)}
            if run.status == "completed":
                await notify(nb, run.requested_by, "labels_ready", "Labels are ready",
                             body=initiative_name, link=link, payload=payload)
            else:
                await notify(nb, run.requested_by, "labels_failed", "Label generation failed",
                             body=run.error or "unknown error", link=link, payload=payload)
            await nb.commit()
    except Exception:
        logger.warning("could not write the inbox row for run %s", run_id, exc_info=True)


async def process_run(db: AsyncSession, run: LabelGenerationRun, *, sessionmaker) -> str:
    run_id = run.id
    initiative_id = run.initiative_id
    label_types = list(run.label_types)
    regenerate_existing = run.regenerate_existing
    dpi_key = run.dpi_key
    # str(uuid) keyed by label type — enqueue_run already validated each
    # entry (key is one of label_types, value an active template of that
    # same type); re-checked below since a template can be deactivated
    # between enqueue and processing.
    template_overrides = dict(run.template_overrides or {})

    try:
        # Another worker may be refreshing this initiative: wait for it, and
        # read the roster after. No refresh starts from here on, because the
        # claim has already committed `running`, so the lock can go at once.
        await lock_labels(db, initiative_id)
        await db.commit()

        initiative = await db.get(Initiative, initiative_id)
        if initiative is None:
            raise RuntimeError(f"initiative {initiative_id} not found")

        move = await load_move(db, initiative)
        template_site_id = initiative.destination_site_id or initiative.origin_site_id

        rosters: dict[str, list] = {}

        async def roster_for(label_type: str) -> list:
            """One roster per ENTITY KIND, loaded at most once per run."""
            kind = entity_for_type(label_type)
            if kind not in rosters:
                rosters[kind] = await load_roster(db, initiative_id, kind)
            return rosters[kind]

        # total is a SUM, not len(roster) * len(label_types) — with two entity
        # kinds in one run the rosters have different lengths.
        total = 0
        for label_type in label_types:
            total += len(await roster_for(label_type))
        processed = generated = skipped = errors = 0
        error_summary: dict[str, int] = {}
        error_details: list[dict] = []
        seen_unknown: set[str] = set()
        pending: list[_PendingLabel] = []

        async def write_pending() -> None:
            """Called before every commit: `generated` counts written labels only."""
            nonlocal generated, errors
            written, refused = await _write_pending(
                db, pending, error_summary=error_summary, error_details=error_details)
            generated += written
            errors += refused

        run.total = total
        run.processed = 0
        run.heartbeat_at = datetime.now(UTC)
        await db.commit()

        canceled = False
        batch_count = 0

        for label_type in label_types:
            if canceled:
                break
            entity_type = entity_for_type(label_type)
            roster = await roster_for(label_type)
            override_id = template_overrides.get(label_type)
            if override_id is not None:
                # the override wins even when an auto-match exists; if it
                # was deactivated since enqueue (or no longer prints at the
                # run's DPI), fall through to "no template" for this type
                # rather than silently reverting to the auto-match the
                # operator overrode.
                template = await db.get(LabelTemplate, uuid.UUID(override_id))
                if not _prints_at(template, dpi_key):
                    template = None
            else:
                template = await select_template(db, label_type, template_site_id, dpi_key)
            setup: _PrintSetup | None = None
            existing_by_entity: dict[uuid.UUID, _Existing] = {}
            if template is not None:
                setup = await _print_setup(db, template)
                existing_by_entity = await _load_existing_for_type(
                    db, initiative_id, label_type, entity_type=entity_type, dpi_key=dpi_key)

            for row in roster:
                item = _item_label(row)

                if template is None:
                    key = f"no_template:{label_type}"
                    error_summary[key] = error_summary.get(key, 0) + 1
                    errors += 1
                    _record_error(error_details, item=item, label_type=label_type,
                                 kind="no_template", message=f"No active template for {label_type}")
                else:
                    outcome = _render_one(
                        initiative_id=initiative_id, run_id=run_id,
                        regenerate_existing=regenerate_existing, row=row, item=item,
                        label_type=label_type, entity_type=entity_type, template=template,
                        setup=setup, move=move, seen_unknown=seen_unknown,
                        error_summary=error_summary, error_details=error_details,
                        existing_by_entity=existing_by_entity)
                    if isinstance(outcome, _PendingLabel):
                        pending.append(outcome)
                    elif outcome == "skipped":
                        skipped += 1
                    else:
                        errors += 1

                processed += 1
                batch_count += 1
                if batch_count >= BATCH_SIZE:
                    await write_pending()
                    run.current_label_type = label_type
                    run.current_item = item
                    run.processed, run.generated = processed, generated
                    run.skipped, run.errors = skipped, errors
                    run.error_summary = dict(error_summary)
                    run.error_details = list(error_details)
                    run.heartbeat_at = datetime.now(UTC)
                    await db.commit()
                    batch_count = 0
                    if await _cancel_requested(db, run_id):
                        canceled = True
                        break
            if canceled:
                break

        await write_pending()
        status = "canceled" if canceled else "completed"
        run.status = status
        run.total, run.processed = total, processed
        run.generated, run.skipped, run.errors = generated, skipped, errors
        run.error_summary = dict(error_summary)
        run.error_details = list(error_details)
        run.current_label_type = None
        run.current_item = None
        run.finished_at = datetime.now(UTC)
        run.heartbeat_at = datetime.now(UTC)
        await db.commit()
    except Exception as exc:
        logger.exception("run %s failed: %s", run_id, exc)
        try:
            await db.rollback()
        except Exception:
            logger.warning("could not roll back the build session for run %s",
                           run_id, exc_info=True)
        async with sessionmaker() as fin:
            fresh = await fin.get(LabelGenerationRun, run_id)
            if fresh is not None:
                fresh.status = "failed"
                fresh.error = f"{type(exc).__name__}: {exc}"[:ERROR_MAX]
                fresh.finished_at = datetime.now(UTC)
                await fin.commit()
        await _notify(sessionmaker, run_id)
        return "failed"

    await _notify(sessionmaker, run_id)
    return status
