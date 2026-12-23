"""New labels for assets whose source or destination location was updated.

With System settings › Labels › Auto generate labels on location update on,
the edit that moves an asset adds it to `label_refresh_queue` in its own
transaction (`queue_location_refresh`), and the label worker empties that
queue between runs (`refresh_once`). The edit never waits for a label and
never fails because of one. Turning the setting off also stops what is still
waiting: the worker drops those rows instead of making their labels.

What a queued asset gets: every label type and DPI its initiative already
has asset labels for, from the template its own label was made from, so one
picked by hand on Generate Labels is kept. An initiative with no asset
labels yet gets its first ones (FIRST_LABEL_TYPES at FIRST_LABEL_DPI).
Labels are generated as a run does it (runner.py `_render_one`, then
`_write_pending`), so one whose printed text is the same is left alone; a
label from here has no `run_id`. When nothing can be generated the old label
stays, and reads as out of date (staleness.py).

The queue: each initiative is refreshed in a transaction of its own that
locks the rows it works on and deletes exactly those. A row added
meanwhile, even for the same asset, stays for the next pass: the worker may
have read the roster before that edit.

Two label workers can share a database (two-slot environments always do),
and whoever writes a label last must be the one who read the location last.
So one initiative's labels are written by one of them at a time: a refresh
holds the initiative's lock (jobs.try_lock_labels) from before it takes the
rows until it commits, and leaves the initiative for a later pass when
another refresh has it. An initiative with a run going is left as well; a
run that starts during a refresh waits for it (runner.process_run)."""

import logging
import uuid
from collections import Counter
from collections.abc import Collection, Sequence

from sqlalchemy import Row, delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.db.models import (
    GeneratedLabel,
    Initiative,
    InitiativeAsset,
    LabelGenerationRun,
    LabelRefresh,
    LabelTemplate,
    LabelVocab,
)
from serversherpa.labels.generate.jobs import try_lock_labels
from serversherpa.labels.generate.roster import load_move, load_roster
from serversherpa.labels.generate.runner import (
    _connection_lost,
    _item_label,
    _load_existing_for_type,
    _PendingLabel,
    _print_setup,
    _prints_at,
    _PrintSetup,
    _render_one,
    _write_pending,
)
from serversherpa.labels.generate.select import select_template
from serversherpa.labels.generate.values import AssetRow
from serversherpa.system.config_store import read_section

logger = logging.getLogger("serversherpa.labels.generate.refresh")

BATCH_SIZE = 200

# An initiative's first labels: the pair V2 made for every asset on a move, at
# the DPI Generate Labels starts on.
FIRST_LABEL_TYPES = ("top", "front")
FIRST_LABEL_DPI = "300"

# Where an asset comes from and goes to, on its initiative row.
LOCATION_FIELDS: tuple[str, ...] = (
    "source_pod", "source_rack", "source_ru", "source_position",
    "destination_pod", "destination_rack", "destination_ru", "destination_position")


# ── the edit's side ──────────────────────────────────────────────────

def location_of(row: InitiativeAsset) -> tuple:
    """The row's LOCATION_FIELDS values, in order: different before and
    after an edit means the asset's location was updated."""
    return tuple(getattr(row, field) for field in LOCATION_FIELDS)


async def queue_location_refresh(
    db: AsyncSession, initiative_id: uuid.UUID, asset_ids: Collection[uuid.UUID],
) -> int:
    """Queue new labels for the assets whose location the caller updated on
    this initiative, if the setting is on. Returns the rows added. They are
    part of the caller's transaction; this never commits."""
    ids = dict.fromkeys(asset_ids)                        # de-dupe, keep order
    if not ids or not await _switched_on(db):
        return 0
    await db.execute(insert(LabelRefresh), [
        {"initiative_id": initiative_id, "asset_id": asset_id} for asset_id in ids])
    return len(ids)


async def _switched_on(db: AsyncSession) -> bool:
    return (await read_section(db, "labels"))["auto_generate_on_location_update"]


# ── the worker's side ────────────────────────────────────────────────

async def refresh_once(sessionmaker) -> bool:
    """Refresh the labels of one batch of queued assets or, when the setting
    is off by now, drop that batch. False when nothing could be done: the
    queue is empty, or all of it waits for a run or is with another worker."""
    async with sessionmaker() as db:
        batch = await _take(db)
        if batch and not await _switched_on(db):
            await _finish(db, [row.id for row in batch])
            logger.info("auto generate labels on location update is off: "
                        "dropped %d queued asset(s)", len(batch))
            return True
    by_initiative: dict[uuid.UUID, list[uuid.UUID]] = {}
    for row in batch:
        by_initiative.setdefault(row.initiative_id, []).append(row.id)
    worked = False
    for initiative_id, row_ids in by_initiative.items():
        if await _refresh_initiative(sessionmaker, initiative_id, row_ids):
            worked = True
    return worked


async def _take(db: AsyncSession, row_ids: Collection[uuid.UUID] | None = None) -> Sequence[Row]:
    """Lock the oldest queue rows (of `row_ids`, when given) until `db`'s
    transaction ends, leaving out rows another worker has and initiatives
    with a run going."""
    run_going = select(LabelGenerationRun.id).where(
        LabelGenerationRun.initiative_id == LabelRefresh.initiative_id,
        LabelGenerationRun.status == "running").exists()
    query = (select(LabelRefresh.id, LabelRefresh.initiative_id, LabelRefresh.asset_id)
             .where(~run_going).order_by(LabelRefresh.created_at).limit(BATCH_SIZE)
             .with_for_update(skip_locked=True))
    if row_ids is not None:
        query = query.where(LabelRefresh.id.in_(row_ids))
    return (await db.execute(query)).all()


async def _refresh_initiative(
    sessionmaker, initiative_id: uuid.UUID, row_ids: Collection[uuid.UUID],
) -> bool:
    """Refresh one initiative's queued assets in one transaction. False when
    its rows can't be had after all (another worker, or a run, was first).

    An unexpected error costs this initiative's rows, not the others': they
    are deleted, so they are not tried again forever. When the database is
    down (the connection is lost, or they can't be deleted either) it
    raises, and the rows are there next time."""
    taken: list[uuid.UUID] = []
    try:
        async with sessionmaker() as db:                  # closing it rolls back
            if not await try_lock_labels(db, initiative_id):
                return False
            rows = await _take(db, row_ids)
            taken = [row.id for row in rows]
            if not taken:
                return False
            assets, counts, error_details = await _generate_labels(
                db, initiative_id, {row.asset_id for row in rows})
            await _finish(db, taken)
        logger.info("initiative %s: refreshed %d asset(s): %d generated, %d skipped, %d errors",
                    initiative_id, assets, counts["generated"], counts["skipped"],
                    counts["error"])
        if counts["error"]:
            logger.warning("initiative %s: %d label(s) could not be generated: %s",
                           initiative_id, counts["error"], error_details)
        return True
    except Exception as exc:
        if not taken or _connection_lost(exc):            # not this initiative's doing
            raise
        logger.exception("initiative %s: label refresh failed, dropping %d queued asset(s)",
                         initiative_id, len(taken))
    async with sessionmaker() as db:
        await _finish(db, taken)
    return True


async def _finish(db: AsyncSession, taken: Collection[uuid.UUID]) -> None:
    """Take the rows this worker locked off the queue, and commit."""
    await db.execute(delete(LabelRefresh).where(LabelRefresh.id.in_(taken)))
    await db.commit()


async def _generate_labels(
    db: AsyncSession, initiative_id: uuid.UUID, asset_ids: Collection[uuid.UUID],
) -> tuple[int, Counter[str], list[dict]]:
    """Generate every label these assets should have. Returns how many of
    them are still on the initiative, the number of labels generated,
    skipped and in error, and the errors' details."""
    initiative = await db.get(Initiative, initiative_id)
    move = await load_move(db, initiative)
    roster = await load_roster(db, initiative_id, "asset", asset_ids)
    site_id = initiative.destination_site_id or initiative.origin_site_id

    counts: Counter[str] = Counter()
    error_summary: dict[str, int] = {}
    error_details: list[dict] = []
    seen_unknown: set[str] = set()
    for label_type, dpi_key, default_id in await _labels_to_make(db, initiative_id, site_id):
        existing = await _load_existing_for_type(
            db, initiative_id, label_type, entity_type="asset", dpi_key=dpi_key,
            entity_ids=asset_ids)
        usable: dict[uuid.UUID, tuple[LabelTemplate, _PrintSetup] | None] = {}
        no_template = 0
        pending: list[_PendingLabel] = []
        for row in roster:
            label = existing.get(row.entity_id)
            if label is None and not _has_location(row):
                continue
            wanted_id = label.template_id if label is not None else default_id
            if wanted_id not in usable:
                usable[wanted_id] = await _usable_template(
                    db, wanted_id, label_type, dpi_key, site_id)
            if usable[wanted_id] is None:
                no_template += 1
                continue
            template, setup = usable[wanted_id]
            outcome = _render_one(
                initiative_id=initiative_id, run_id=None, regenerate_existing=False,
                row=row, item=_item_label(row), label_type=label_type, entity_type="asset",
                template=template, setup=setup, move=move, seen_unknown=seen_unknown,
                error_summary=error_summary, error_details=error_details,
                existing_by_entity=existing)
            if isinstance(outcome, _PendingLabel):
                pending.append(outcome)
            else:
                counts[outcome] += 1
        # one statement per type and DPI: at most BATCH_SIZE assets each
        generated, refused = await _write_pending(
            db, pending, error_summary=error_summary, error_details=error_details)
        counts["generated"] += generated
        counts["error"] += refused
        if no_template:
            logger.warning("initiative %s: no active %s template at %s DPI, "
                           "%d asset(s) left as they are",
                           initiative_id, label_type, dpi_key, no_template)
    return len(roster), counts, error_details


async def _labels_to_make(
    db: AsyncSession, initiative_id: uuid.UUID, site_id: uuid.UUID | None,
) -> Sequence[tuple[str, str, uuid.UUID]]:
    """The label types and DPIs the initiative has asset labels for, each
    with the template of its newest label: what an asset without that label
    uses. With no asset labels at all, the first ones to make."""
    in_use = (await db.execute(
        select(GeneratedLabel.label_type, GeneratedLabel.dpi_key, GeneratedLabel.template_id)
        .distinct(GeneratedLabel.label_type, GeneratedLabel.dpi_key)
        .where(GeneratedLabel.initiative_id == initiative_id,
               GeneratedLabel.entity_type == "asset")
        .order_by(GeneratedLabel.label_type, GeneratedLabel.dpi_key,
                  GeneratedLabel.generated_at.desc()))).all()
    if in_use:
        return in_use

    active = set(await db.scalars(select(LabelVocab.key).where(
        LabelVocab.kind == "type", LabelVocab.key.in_(FIRST_LABEL_TYPES),
        LabelVocab.is_active.is_(True))))
    first = []
    for label_type in FIRST_LABEL_TYPES:
        template = (await select_template(db, label_type, site_id, FIRST_LABEL_DPI)
                    if label_type in active else None)
        if template is None:
            logger.info("initiative %s: no first %s labels, the type is off or has no "
                        "template at %s DPI", initiative_id, label_type, FIRST_LABEL_DPI)
        else:
            first.append((label_type, FIRST_LABEL_DPI, template.id))
    return first


def _has_location(row: AssetRow) -> bool:
    # the payload has every LOCATION_FIELDS value, under the same names
    return any(row.payload[field] not in (None, "") for field in LOCATION_FIELDS)


async def _usable_template(
    db: AsyncSession, template_id: uuid.UUID, label_type: str, dpi_key: str,
    site_id: uuid.UUID | None,
) -> tuple[LabelTemplate, _PrintSetup] | None:
    """The template, or the automatic choice when it can't be used any more
    (None when there is none)."""
    template = await db.get(LabelTemplate, template_id)
    if not _prints_at(template, dpi_key):
        template = await select_template(db, label_type, site_id, dpi_key)
    return None if template is None else (template, await _print_setup(db, template))
