"""A move's roster rows and the values a label prints from them.

The runner generates labels from these and staleness.py compares a stored
label to them, so the two always build a value the same way: the label
builder's field values for a builder template, the placeholder catalog
plus the template's own generation rules for an older one."""

import uuid
from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.db.models import (
    Asset,
    AssetModel,
    Container,
    ContainerAsset,
    Initiative,
    InitiativeAsset,
    LabelPlaceholder,
    LabelTemplate,
    Site,
)
from serversherpa.db.ordering import natural
from serversherpa.labels.fields import field_values
from serversherpa.labels.generate.payloads import (
    asset_payload,
    container_payload,
    label_context,
    load_status_labels,
)
from serversherpa.labels.generate.values import AssetRow, ContainerRow, Sites, values_for_row
from serversherpa.labels.kiosk_templates import design_schema


@dataclass(frozen=True)
class MoveInputs:
    """What every label of one move is built from besides its own row."""

    initiative: Initiative
    sites: Sites
    context: dict               # what a builder template reads (label_context)
    catalog_keys: list[str]     # the active placeholders, for an older template


async def load_move(db: AsyncSession, initiative: Initiative) -> MoveInputs:
    origin = (await db.get(Site, initiative.origin_site_id)
              if initiative.origin_site_id else None)
    destination = (await db.get(Site, initiative.destination_site_id)
                   if initiative.destination_site_id else None)
    catalog_keys = list(await db.scalars(
        select(LabelPlaceholder.key).where(LabelPlaceholder.is_active.is_(True))))
    return MoveInputs(
        initiative=initiative, sites=Sites(origin=origin, destination=destination),
        context=label_context(initiative, origin, destination), catalog_keys=catalog_keys)


async def load_roster(
    db: AsyncSession, initiative_id: uuid.UUID, entity_type: str,
    entity_ids: Collection[uuid.UUID] | None = None,
) -> list[AssetRow] | list[ContainerRow]:
    """The move's roster of one entity kind ("asset" or "container", see
    `entity_for_type`), or only its `entity_ids`."""
    load = _load_containers if entity_type == "container" else _load_assets
    return await load(db, initiative_id, entity_ids)


async def _load_assets(db: AsyncSession, initiative_id: uuid.UUID,
                       entity_ids: Collection[uuid.UUID] | None) -> list[AssetRow]:
    on_move = [InitiativeAsset.initiative_id == initiative_id]
    if entity_ids is not None:
        on_move.append(InitiativeAsset.asset_id.in_(entity_ids))
    rows = (await db.execute(
        select(Asset, InitiativeAsset, AssetModel)
        .join(InitiativeAsset, InitiativeAsset.asset_id == Asset.id)
        .outerjoin(AssetModel, AssetModel.id == Asset.model_id)
        .where(*on_move)
        .order_by(Asset.legacy_id))).all()
    statuses = await load_status_labels(db, "asset")
    # the crate each asset is packed in, as /kiosk/sync/assets sends it
    packed_in = dict((await db.execute(
        select(ContainerAsset.asset_id, ContainerAsset.container_id)
        .join(InitiativeAsset, InitiativeAsset.asset_id == ContainerAsset.asset_id)
        .where(*on_move))).all())
    return [
        AssetRow(asset_id=asset.id, legacy_id=asset.legacy_id, name=asset.name,
                serial_number=asset.serial_number, make=model.make if model else None,
                model=model.model if model else None, source_rack=ia.source_rack,
                source_ru=ia.source_ru, source_position=ia.source_position,
                destination_rack=ia.destination_rack, destination_ru=ia.destination_ru,
                destination_position=ia.destination_position,
                payload=asset_payload(asset, ia, model, statuses,
                                      container_id=packed_in.get(asset.id)))
        for asset, ia, model in rows
    ]


async def _load_containers(db: AsyncSession, initiative_id: uuid.UUID,
                           entity_ids: Collection[uuid.UUID] | None) -> list[ContainerRow]:
    """The initiative's live containers. Archived containers are excluded:
    a crate that has been archived should not be getting fresh labels (the
    Avery PDF path still labels them — see that feature's follow-ups)."""
    query = (select(Container, Site.name)
             .outerjoin(Site, Site.id == Container.site_id)
             .where(Container.initiative_id == initiative_id,
                    Container.archived_at.is_(None))
             .order_by(natural(Container.name)))
    if entity_ids is not None:
        query = query.where(Container.id.in_(entity_ids))
    rows = (await db.execute(query)).all()
    ids = [c.id for c, _ in rows]
    counts = dict((await db.execute(
        select(ContainerAsset.container_id, func.count())
        .where(ContainerAsset.container_id.in_(ids))
        .group_by(ContainerAsset.container_id))).all()) if ids else {}
    statuses = await load_status_labels(db, "container")
    types = await load_status_labels(db, "container_type")
    return [ContainerRow(container_uuid=c.id, legacy_id=c.legacy_id,
                         name=c.name, label_tag=c.label_tag,
                         payload=container_payload(
                             c, status_labels=statuses, type_labels=types,
                             site_name=site_name, asset_count=counts.get(c.id, 0)))
            for c, site_name in rows]


def row_values(template: LabelTemplate, row: AssetRow | ContainerRow,
               move: MoveInputs) -> dict[str, str]:
    """Every value `template` could print for one roster row. A label
    builder design prints the builder's field values (the laptop edge's
    text), an older template the placeholder catalog."""
    if design_schema(template) >= 2:
        return field_values(row.payload, move.context)
    return values_for_row(row, move.initiative, move.sites, move.catalog_keys,
                          generation_rules=template.generation_rules)
