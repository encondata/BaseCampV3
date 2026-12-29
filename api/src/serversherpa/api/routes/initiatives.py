"""Initiatives — unified V2 projects/events/moves (one entity, an
initiative_type vocabulary field, nullable move-only block). Reads are
client-scoped (a client-anchored actor sees only their own client_id's
rows, 404 on anything else); writes stay globally anchored. People
assignments and initiative↔initiative links live here too (the
initiative is the aggregate root)."""

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import PurePosixPath

from fastapi import APIRouter, File, Form, HTTPException, Request, Response, UploadFile
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from serversherpa.access.defaults import GATE_BYPASS_RANK
from serversherpa.access.scope import roster_row_condition, scope_conditions
from serversherpa.api.bulk_routes import bulk_http_error, require_bulk_rank
from serversherpa.api.deps import AuthContext, CurrentUser, DbSession, require_permission
from serversherpa.api.schemas import (
    AssetTotalsOut, ImportCommitIn, ImportJobOut, InitiativeAssetOut, InitiativeAssetsAddIn,
    InitiativeAssetSummary, InitiativeAssetUpdateIn, InitiativeCreateIn,
    InitiativeDetailOut, InitiativeItem, InitiativeLinkAddIn,
    InitiativeLinkRow, InitiativeLinksOut, InitiativeLinkUpdateIn,
    InitiativeNextColorOut, InitiativePersonAddIn, InitiativePersonRow,
    InitiativePersonUpdateIn, InitiativeUpdateIn, KioskPasswordOut, PlacementRecheckOut,
)
from serversherpa.assets.placement import asset_placements
from serversherpa.clientgroups.service import rematch_initiative, rematch_rows
from serversherpa.db.models import (
    Asset, AssetCategory, AssetModel, Client, ImportJob, Initiative, InitiativeAsset,
    InitiativeLink, InitiativePerson, Partner, Person, Site, StatusValue,
)
from serversherpa.db.ordering import natural
from serversherpa.imports import ft_matches
from serversherpa.imports.client_choices import ChoiceError, stored_choices
from serversherpa.imports.ft_record import is_flagged
from serversherpa.imports.job_options import without_worker_keys
from serversherpa.imports.parsing import (
    MAX_BYTES, ImportFileError, build_template_csv, build_template_xlsx, template_columns,
)
from serversherpa.imports.upload_check import check_upload
from serversherpa.labels.generate.refresh import LOCATION_FIELDS, queue_location_refresh
from serversherpa.learning import assign as learning_assign
from serversherpa.learning import codes as learning_codes
from serversherpa.learning.invites import send_markers as learning_send_markers
from serversherpa.notifications.status_changes import announce_initiative_status_changed
from serversherpa.people import assign_bulk, team_bulk
from serversherpa.racks.recheck import recheck_placement
from serversherpa.scans.manual import record_status_edit, stamp_rule_failure
from serversherpa.services import move_password as move_password_service
from serversherpa.services.audit import audit, diff, snapshot
from serversherpa.services.initiatives import (
    SITE_FIELDS, ancestor_ids, code_taken, create_initiative_row, is_code_clash, next_color,
    ref_problem,
)
from serversherpa.services.initiatives import INITIATIVE_PALETTE  # noqa: F401  (tests import it from here)
from serversherpa.services.storage import put_object
from serversherpa.status_rules.engine import RuleExecutionError

router = APIRouter(prefix="/initiatives", tags=["initiatives"])
logger = logging.getLogger(__name__)

RULE_FAILED_REASON = (
    "one of its actions could not be saved, so your edit was not saved either. "
    "The Executions tab on the Status rules page shows the error.")

NON_NULLABLE_FIELDS = ("name", "initiative_type", "status")


def _err(status: int, code: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, **extra})


KIOSK_PASSWORD_INDEX = "ux_initiatives_kiosk_password_fp"


def _is_password_clash(exc: IntegrityError) -> bool:
    """True only when the failure is the unique kiosk-password fingerprint
    index; any other integrity error (a vanished foreign key, say) is not."""
    return KIOSK_PASSWORD_INDEX in str(getattr(exc, "orig", "")) or KIOSK_PASSWORD_INDEX in str(exc)


async def _require_parent_in_scope(db: DbSession, initiative_id: uuid.UUID,
                                   actor: AuthContext, code: str) -> None:
    """A child row (assignment, link, roster row, import job) is reachable
    only through its parent initiative's scope. Re-raise as the CHILD's own
    404 code so a foreign id is indistinguishable from a nonexistent one."""
    try:
        await _get_initiative(db, initiative_id, actor)
    except HTTPException:
        raise _err(404, code) from None


def _require_global(actor: AuthContext) -> None:
    """Initiative writes are globally anchored (same posture as assets and
    sites): a client-anchored role handed `initiatives:change` through an
    Access-control override still may not author or edit initiatives.

    Ordering rule for every mutating route below: resolve the target row
    through `_get_initiative` FIRST (an out-of-scope id must read as 404 —
    an actor never learns an id exists), then call this. Routes with no
    target row to resolve (create) call it straight away."""
    if not actor.access.is_global:
        raise _err(403, "forbidden")


async def _get_initiative(db: DbSession, initiative_id: uuid.UUID,
                          actor: AuthContext) -> Initiative:
    initiative = await db.get(Initiative, initiative_id)
    if initiative is None:
        raise _err(404, "initiative_not_found")
    cond = scope_conditions("initiatives", actor.access, actor.person.id)
    if cond is not None:
        visible = await db.scalar(
            select(Initiative.id).where(Initiative.id == initiative_id, cond))
        if visible is None:
            raise _err(404, "initiative_not_found")
    return initiative


async def _vocab(db: DbSession) -> dict[str, dict]:
    """{record_type: {key: (label, color)}} for the three chip vocabularies."""
    rows = (await db.scalars(select(StatusValue).where(
        StatusValue.record_type.in_(
            ("initiative", "initiative_type", "initiative_sub_type"))))).all()
    out: dict[str, dict] = {"initiative": {}, "initiative_type": {},
                            "initiative_sub_type": {}}
    for s in rows:
        out[s.record_type][s.key] = (s.label, s.color)
    return out


async def _context(db: DbSession, initiatives: list[Initiative],
                   actor: AuthContext) -> tuple:
    vocab = await _vocab(db)
    site_ids = {getattr(i, f) for i in initiatives for f in SITE_FIELDS
                if getattr(i, f)}
    sites = dict((await db.execute(
        select(Site.id, Site.name).where(Site.id.in_(site_ids))
    )).all()) if site_ids else {}
    client_ids = {i.client_id for i in initiatives if i.client_id}
    clients = dict((await db.execute(
        select(Client.id, Client.name).where(Client.id.in_(client_ids))
    )).all()) if client_ids else {}
    partner_ids = {i.shipping_partner_id for i in initiatives
                   if i.shipping_partner_id}
    partners = dict((await db.execute(
        select(Partner.id, Partner.name).where(Partner.id.in_(partner_ids))
    )).all()) if partner_ids else {}
    ids = [i.id for i in initiatives]
    people_counts = dict((await db.execute(
        select(InitiativePerson.initiative_id, func.count())
        .where(InitiativePerson.initiative_id.in_(ids))
        .group_by(InitiativePerson.initiative_id)
    )).all()) if ids else {}
    # `links_count` must count exactly the rows `_link_rows` would show:
    # counting unfiltered leaked the cardinality of another client's link
    # graph ("you are linked to 3 things you may not see").
    cond = scope_conditions("initiatives", actor.access, actor.person.id)
    children_q = (select(InitiativeLink.parent_id, func.count())
                  .join(Initiative, Initiative.id == InitiativeLink.child_id)
                  .where(InitiativeLink.parent_id.in_(ids))
                  .group_by(InitiativeLink.parent_id))
    parents_q = (select(InitiativeLink.child_id, func.count())
                 .join(Initiative, Initiative.id == InitiativeLink.parent_id)
                 .where(InitiativeLink.child_id.in_(ids))
                 .group_by(InitiativeLink.child_id))
    if cond is not None:
        children_q = children_q.where(cond)
        parents_q = parents_q.where(cond)
    child_counts = dict((await db.execute(children_q)).all()) if ids else {}
    parent_counts = dict((await db.execute(parents_q)).all()) if ids else {}
    link_counts = {i: child_counts.get(i, 0) + parent_counts.get(i, 0)
                   for i in ids}
    # parent_id (and its chip role) obey the SAME scope as links_count: a
    # child whose parent the actor cannot see gets None, so the id alone
    # never confirms that an out-of-scope initiative exists. First link
    # wins if a legacy row somehow has two -- the tree builder tolerates
    # that too. `created_at` alone does not decide that: it defaults to
    # transaction-scoped now(), so two links written in one transaction
    # carry the identical timestamp and the winner would be whatever the
    # planner returned first. `id` breaks the tie, so the same child gets
    # the same parent on every request.
    parent_q = (select(InitiativeLink.child_id, InitiativeLink.parent_id,
                       InitiativeLink.role)
                .join(Initiative, Initiative.id == InitiativeLink.parent_id)
                .where(InitiativeLink.child_id.in_(ids))
                .order_by(InitiativeLink.child_id, InitiativeLink.created_at,
                          InitiativeLink.id))
    if cond is not None:
        parent_q = parent_q.where(cond)
    parent_of: dict[uuid.UUID, tuple[uuid.UUID, str | None]] = {}
    for child_id, parent_id, role in (
            (await db.execute(parent_q)).all() if ids else []):
        parent_of.setdefault(child_id, (parent_id, role))
    # the timeline's learning marker: when invites went out / will go out
    learning_send = await learning_send_markers(db, initiatives)
    return (vocab, sites, clients, partners, people_counts, link_counts, parent_of,
            learning_send)


def _item(i: Initiative, vocab: dict, sites: dict, clients: dict,
          partners: dict, people_counts: dict, link_counts: dict,
          parent_of: dict, learning_send: dict) -> dict:
    s_label, s_color = vocab["initiative"].get(
        i.status, (i.status, "#51606f"))
    t_label, t_color = vocab["initiative_type"].get(
        i.initiative_type, (i.initiative_type, "#51606f"))
    st_label, st_color = (vocab["initiative_sub_type"].get(
        i.sub_type, (i.sub_type, "#51606f"))
        if i.sub_type is not None else (None, None))
    return {
        "id": i.id, "name": i.name, "code": i.code, "description": i.description,
        "color": i.color,
        "initiative_type": i.initiative_type,
        "type_label": t_label, "type_color": t_color,
        "sub_type": i.sub_type,
        "sub_type_label": st_label, "sub_type_color": st_color,
        "status": i.status, "status_label": s_label, "status_color": s_color,
        "client_id": i.client_id, "client_name": clients.get(i.client_id),
        "site_id": i.site_id, "site_name": sites.get(i.site_id),
        "location": i.location,
        "scheduled_start": i.scheduled_start,
        "scheduled_end": i.scheduled_end,
        "sky_command_project_id": i.sky_command_project_id,
        "origin_site_id": i.origin_site_id,
        "origin_site_name": sites.get(i.origin_site_id),
        "destination_site_id": i.destination_site_id,
        "destination_site_name": sites.get(i.destination_site_id),
        "real_start_at": i.real_start_at, "real_end_at": i.real_end_at,
        "priority_devices": i.priority_devices,
        "shipping_types": i.shipping_types or [],
        "shipping_partner_id": i.shipping_partner_id,
        "shipping_partner_name": partners.get(i.shipping_partner_id),
        "origin_tech_partner_id": i.origin_tech_partner_id,
        "origin_cable_partner_id": i.origin_cable_partner_id,
        "origin_logistics_partner_id": i.origin_logistics_partner_id,
        "destination_tech_partner_id": i.destination_tech_partner_id,
        "destination_cable_partner_id": i.destination_cable_partner_id,
        "destination_logistics_partner_id": i.destination_logistics_partner_id,
        "origin_vendor_involved": i.origin_vendor_involved,
        "destination_vendor_involved": i.destination_vendor_involved,
        "people_count": people_counts.get(i.id, 0),
        "links_count": link_counts.get(i.id, 0),
        "parent_id": parent_of.get(i.id, (None, None))[0],
        "parent_role": parent_of.get(i.id, (None, None))[1],
        "archived_at": i.archived_at, "created_at": i.created_at,
        "kiosk_password_set": i.kiosk_password_fp is not None,
        "learning_send_at": learning_send.get(i.id),
    }


async def _people_rows(db: DbSession, initiative_id: uuid.UUID,
                       actor: AuthContext) -> list[InitiativePersonRow]:
    rows = (await db.execute(
        select(InitiativePerson, Person)
        .join(Person, Person.id == InitiativePerson.person_id)
        .where(InitiativePerson.initiative_id == initiative_id)
        .order_by(InitiativePerson.created_at))).all()
    work_types = {s.key: (s.label, s.color) for s in await db.scalars(
        select(StatusValue).where(
            StatusValue.record_type == "initiative_work_type"))}
    site_ids = {m.site_worked_id for m, _ in rows if m.site_worked_id}
    sites = dict((await db.execute(
        select(Site.id, Site.name).where(Site.id.in_(site_ids))
    )).all()) if site_ids else {}
    out = []
    for m, person in rows:
        wt_label, wt_color = (work_types.get(m.work_type,
                                             (m.work_type, "#51606f"))
                              if m.work_type is not None else (None, None))
        out.append(InitiativePersonRow(
            id=m.id, person_id=person.id,
            person_name=f"{person.first_name} {person.last_name}",
            work_type=m.work_type,
            work_type_label=wt_label, work_type_color=wt_color,
            site_worked_id=m.site_worked_id,
            site_worked_name=sites.get(m.site_worked_id),
            # internal performance ratings never leave the org — a
            # client-anchored actor gets None regardless of the stored value
            rating=m.rating if actor.access.is_global else None,
            created_at=m.created_at))
    return out


async def _link_rows(
    db: DbSession, initiative_id: uuid.UUID, actor: AuthContext,
) -> tuple[list[InitiativeLinkRow], list[InitiativeLinkRow]]:
    vocab = await _vocab(db)

    def row(link: InitiativeLink, other: Initiative) -> InitiativeLinkRow:
        t_label, t_color = vocab["initiative_type"].get(
            other.initiative_type, (other.initiative_type, "#51606f"))
        s_label, s_color = vocab["initiative"].get(
            other.status, (other.status, "#51606f"))
        return InitiativeLinkRow(
            id=link.id, other_id=other.id, other_name=other.name,
            other_type=other.initiative_type,
            other_type_label=t_label, other_type_color=t_color,
            other_status_label=s_label, other_status_color=s_color,
            role=link.role, sort_order=link.sort_order, notes=link.notes,
            created_at=link.created_at)

    children_q = (select(InitiativeLink, Initiative)
                 .join(Initiative, Initiative.id == InitiativeLink.child_id)
                 .where(InitiativeLink.parent_id == initiative_id))
    parents_q = (select(InitiativeLink, Initiative)
                .join(Initiative, Initiative.id == InitiativeLink.parent_id)
                .where(InitiativeLink.child_id == initiative_id))
    # A linked initiative outside the actor's own scope must not leak its
    # name/type/status into this initiative's link list — drop those rows
    # entirely for non-global actors instead of exposing the other side.
    cond = scope_conditions("initiatives", actor.access, actor.person.id)
    if cond is not None:
        children_q = children_q.where(cond)
        parents_q = parents_q.where(cond)
    children = (await db.execute(children_q.order_by(
        InitiativeLink.sort_order, InitiativeLink.created_at))).all()
    parents = (await db.execute(parents_q.order_by(
        InitiativeLink.sort_order, InitiativeLink.created_at))).all()
    return ([row(l, o) for l, o in children],
            [row(l, o) for l, o in parents])


async def _detail(db: DbSession, initiative: Initiative,
                  actor: AuthContext) -> InitiativeDetailOut:
    ctx = await _context(db, [initiative], actor)
    children, parents = await _link_rows(db, initiative.id, actor)
    return InitiativeDetailOut(
        **_item(initiative, *ctx),
        people=await _people_rows(db, initiative.id, actor),
        links_children=children, links_parents=parents)


@router.get("", response_model=list[InitiativeItem])
async def list_initiatives(
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "view"),
) -> list[InitiativeItem]:
    query = select(Initiative).order_by(Initiative.created_at.desc())
    cond = scope_conditions("initiatives", actor.access, actor.person.id)
    if cond is not None:
        query = query.where(cond)
    initiatives = list(await db.scalars(query))
    ctx = await _context(db, initiatives, actor)
    return [InitiativeItem(**_item(i, *ctx)) for i in initiatives]


# ── next color ─────────────────────────────────────────────────────
# Declared ABOVE get_initiative: /initiatives/next-color must never be
# swallowed by GET /initiatives/{initiative_id} (which would 422 on the
# non-UUID segment), same as /trucks/map.

@router.get("/next-color", response_model=InitiativeNextColorOut)
async def next_initiative_color(
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "add"),
) -> InitiativeNextColorOut:
    """Exactly what a create would assign right now, so the create modal
    can open with the wheel already on it."""
    _require_global(actor)
    return InitiativeNextColorOut(color=await next_color(db))


@router.get("/{initiative_id}", response_model=InitiativeDetailOut)
async def get_initiative(
    initiative_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "view"),
) -> InitiativeDetailOut:
    return await _detail(
        db, await _get_initiative(db, initiative_id, actor), actor)


async def _check_refs(db: DbSession, data: dict) -> None:
    if problem := await ref_problem(db, data):
        code, extra = problem
        raise _err(422, code, **extra)


@router.post("", response_model=InitiativeDetailOut, status_code=201)
async def create_initiative(
    body: InitiativeCreateIn,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "add"),
) -> InitiativeDetailOut:
    _require_global(actor)
    data = body.model_dump(exclude_none=True)
    if not data.get("name"):
        raise _err(422, "name_required")
    await _check_refs(db, data)
    if await code_taken(db, data.get("code")):
        raise _err(409, "code_in_use")
    try:
        initiative = await create_initiative_row(db, data, actor.person.id)
        await db.commit()
    except IntegrityError as exc:
        # another save took the same code between our check and the insert
        if not is_code_clash(exc):
            raise
        await db.rollback()
        raise _err(409, "code_in_use") from None
    return await _detail(db, initiative, actor)


@router.patch("/{initiative_id}", response_model=InitiativeDetailOut)
async def update_initiative(
    initiative_id: uuid.UUID,
    body: InitiativeUpdateIn,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "change"),
) -> InitiativeDetailOut:
    initiative = await _get_initiative(db, initiative_id, actor)
    _require_global(actor)
    # absent = unchanged; null or "" = clear (hence model_fields_set, not
    # the value). Handled by the move_password service, which audits it
    # as "set"/null — never the value — so it stays out of the field loop.
    wants_password = "kiosk_password" in body.model_fields_set
    new_password = body.kiosk_password
    data = body.model_dump(exclude_unset=True)
    data.pop("kiosk_password", None)
    if wants_password and actor.access.max_rank < GATE_BYPASS_RANK:
        raise _err(403, "kiosk_password_forbidden")
    for field in NON_NULLABLE_FIELDS:
        if field in data and not data[field]:
            raise _err(422, f"{field}_required")
    # Changing initiative_type after creation is admin-and-up only.
    if data.get("initiative_type") not in (None, initiative.initiative_type) \
            and actor.access.max_rank < GATE_BYPASS_RANK:
        raise _err(403, "type_change_forbidden")
    await _check_refs(db, data)
    if "code" in data and await code_taken(db, data["code"], exclude_id=initiative.id):
        raise _err(409, "code_in_use")

    fields = list(data.keys())
    before = snapshot(initiative, fields)
    for field, value in data.items():
        setattr(initiative, field, value)
    changes = diff(before, snapshot(initiative, fields))
    if changes:
        initiative.updated_at = datetime.now(UTC)
        audit(db, actor_id=actor.person.id, entity_type="initiative",
              entity_id=str(initiative_id), action="update", changes=changes)
    if wants_password:
        try:
            if new_password:
                await move_password_service.set_password(
                    db, initiative, new_password, actor_id=actor.person.id)
            else:
                await move_password_service.clear_password(
                    db, initiative, actor_id=actor.person.id)
        except move_password_service.MovePasswordError as exc:
            raise _err(422, exc.code) from None
        except IntegrityError as exc:
            # the flush inside the service can hit the unique fingerprint
            # index when two admins race for the same password (or the code
            # index, when two saves race for the same code)
            if is_code_clash(exc):
                await db.rollback()
                raise _err(409, "code_in_use") from None
            if not (new_password and _is_password_clash(exc)):
                raise
            await db.rollback()
            raise _err(422, "kiosk_password_in_use") from None
    try:
        # inside the race handling: their reads flush the row, so a code
        # or password another save took meanwhile can surface here too
        if "name" in changes:
            await move_password_service.rename_kiosk_identity(db, initiative)
        if "status" in changes \
                and initiative.status in move_password_service.MOVE_LOGIN_BLOCKED_STATUSES:
            await move_password_service.revoke_move_sessions(db, initiative.id)
        if "status" in changes:
            # in this transaction: a save that fails below announces nothing
            await announce_initiative_status_changed(
                db, initiative, old=changes["status"]["from"], new=changes["status"]["to"],
                actor_id=actor.person.id)
        # learning codes last through the initiative's last day
        if learning_codes.EXPIRY_FIELDS & changes.keys():
            await db.flush()
            await learning_codes.refresh_expiry(db, initiative)
        if "client_id" in changes:
            # the move's Owner values now resolve against another client's groups
            await db.flush()
            await rematch_initiative(db, initiative.id)
        await db.commit()
    except IntegrityError as exc:
        # a racing save took the same code, or a racing admin the same
        # password, between our check and commit; any other integrity
        # failure is neither
        if is_code_clash(exc):
            await db.rollback()
            raise _err(409, "code_in_use") from None
        if not (wants_password and new_password and _is_password_clash(exc)):
            raise
        await db.rollback()
        raise _err(422, "kiosk_password_in_use") from None
    return await _detail(db, initiative, actor)


@router.get("/{initiative_id}/kiosk-password", response_model=KioskPasswordOut)
async def get_kiosk_password(
    initiative_id: uuid.UUID,
    db: DbSession,
    response: Response,
    actor: AuthContext = require_permission("initiatives", "view"),
) -> KioskPasswordOut:
    """Show the move's kiosk password to an admin (audited): it is shared
    with crews out loud, so it has to be readable back. Never cached."""
    response.headers["Cache-Control"] = "no-store"
    initiative = await _get_initiative(db, initiative_id, actor)
    _require_global(actor)
    if actor.access.max_rank < GATE_BYPASS_RANK:
        raise _err(403, "kiosk_password_forbidden")
    audit(db, actor_id=actor.person.id, entity_type="initiative",
          entity_id=str(initiative_id), action="kiosk_password.reveal")
    await db.commit()
    return KioskPasswordOut(password=move_password_service.reveal(initiative))


@router.post("/{initiative_id}/archive", status_code=204)
async def archive_initiative(
    initiative_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "delete"),
) -> None:
    initiative = await _get_initiative(db, initiative_id, actor)
    _require_global(actor)
    initiative.archived_at = datetime.now(UTC)
    initiative.updated_at = initiative.archived_at
    audit(db, actor_id=actor.person.id, entity_type="initiative",
          entity_id=str(initiative_id), action="archive")
    # an archived move can't sign a kiosk in, and its kiosks sign out now
    await move_password_service.revoke_move_sessions(db, initiative_id)
    await db.commit()


@router.post("/{initiative_id}/unarchive", status_code=204)
async def unarchive_initiative(
    initiative_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "delete"),
) -> None:
    initiative = await _get_initiative(db, initiative_id, actor)
    _require_global(actor)
    initiative.archived_at = None
    initiative.updated_at = datetime.now(UTC)
    audit(db, actor_id=actor.person.id, entity_type="initiative",
          entity_id=str(initiative_id), action="restore")
    await db.commit()


async def _person_assigned(db: DbSession, initiative_id: uuid.UUID,
                           person_id: uuid.UUID) -> bool:
    return await db.scalar(select(InitiativePerson.id).where(
        InitiativePerson.initiative_id == initiative_id,
        InitiativePerson.person_id == person_id)) is not None


async def _check_person_refs(db: DbSession, data: dict) -> None:
    if data.get("work_type") is not None and await db.scalar(
        select(StatusValue).where(
            StatusValue.record_type == "initiative_work_type",
            StatusValue.key == data["work_type"])) is None:
        raise _err(422, "unknown_work_type")
    if data.get("site_worked_id") is not None and \
            await db.get(Site, data["site_worked_id"]) is None:
        raise _err(422, "site_not_found", field="site_worked_id")
    if data.get("rating") is not None and not 1 <= data["rating"] <= 5:
        raise _err(422, "rating_out_of_range")


@router.get("/{initiative_id}/people",
            response_model=list[InitiativePersonRow])
async def list_initiative_people(
    initiative_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "view"),
) -> list[InitiativePersonRow]:
    await _get_initiative(db, initiative_id, actor)
    return await _people_rows(db, initiative_id, actor)


@router.post("/{initiative_id}/people",
             response_model=list[InitiativePersonRow], status_code=201)
async def add_initiative_person(
    initiative_id: uuid.UUID,
    body: InitiativePersonAddIn,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "change"),
) -> list[InitiativePersonRow]:
    initiative = await _get_initiative(db, initiative_id, actor)
    _require_global(actor)
    data = body.model_dump(exclude_none=True)
    if await db.get(Person, data["person_id"]) is None:
        raise _err(422, "person_not_found")
    await _check_person_refs(db, data)
    if await _person_assigned(db, initiative_id, data["person_id"]):
        raise _err(409, "duplicate_person")
    db.add(InitiativePerson(initiative_id=initiative_id, **data))
    initiative.updated_at = datetime.now(UTC)
    audit(db, actor_id=actor.person.id, entity_type="initiative",
          entity_id=str(initiative_id), action="person_add",
          changes={"person_id": {"from": None,
                                 "to": str(data["person_id"])}})
    try:
        # flush first so the learning rules see the new row (its work
        # type); the assignments commit or roll back with the add
        await db.flush()
        await learning_assign.assign_on_add(db, initiative_id, data["person_id"],
                                            actor.person.id)
        await db.commit()
    except IntegrityError as exc:
        # lost the check-then-insert race against a concurrent add of the
        # same (initiative, person) pair — initiative_people_uniq fired.
        # Any other violation is a different bug and must not read as a
        # friendly duplicate (the constraint name is on asyncpg's own
        # exception, chained onto SQLAlchemy's DBAPI wrapper).
        await db.rollback()
        asyncpg_exc = exc.orig.__cause__ if exc.orig is not None else None
        if getattr(asyncpg_exc, "constraint_name", None) != "initiative_people_uniq":
            raise
        raise _err(409, "duplicate_person") from None
    return await _people_rows(db, initiative_id, actor)


# ── bulk assign people to a job ─────────────────────────────────────

_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _attachment(filename: str) -> dict[str, str]:
    return {"Content-Disposition": f'attachment; filename="{filename}"'}


async def _bulk_job(db: DbSession, initiative_id: uuid.UUID, actor: AuthContext) -> Initiative:
    require_bulk_rank(actor)
    job = await _get_initiative(db, initiative_id, actor)
    _require_global(actor)
    if job.archived_at is not None:
        raise _err(409, "initiative_archived")
    return job


async def _team_bulk_body(request: Request) -> tuple[list, dict, set, dict]:
    """(numbered rows, overrides, skip, raw body). Multipart = a first file
    preview (no picks yet); JSON = a re-preview or commit that re-posts the
    preview's cells with the spreadsheet row numbers."""
    try:
        if request.headers.get("content-type", "").startswith("multipart/"):
            form = await request.form()
            upload = form.get("file")
            if upload is None or isinstance(upload, str):
                raise team_bulk.BulkImportError("missing_file")
            numbered = team_bulk.parse_upload(upload.filename or "", await upload.read())
            return numbered, {}, set(), {}
        body = await request.json()
        if not isinstance(body, dict):
            raise team_bulk.BulkImportError("invalid_json")
        numbered = team_bulk.number_posted_rows(body.get("rows"), body.get("row_numbers"))
        overrides = team_bulk.parse_overrides(body.get("overrides"))
        skip = team_bulk.parse_row_list(body.get("skip"), "invalid_skip")
        return numbered, overrides, skip, body
    except team_bulk.BulkImportError as exc:
        raise bulk_http_error(exc) from None
    except ValueError:
        raise _err(422, "invalid_json") from None


@router.get("/{initiative_id}/people/bulk/template")
async def team_bulk_template(
    initiative_id: uuid.UUID, db: DbSession, format: str = "csv",
    actor: AuthContext = require_permission("initiatives", "change"),
):
    await _bulk_job(db, initiative_id, actor)
    if format == "csv":
        return Response(team_bulk.build_template_csv(), media_type="text/csv",
                        headers=_attachment("team-template.csv"))
    if format == "xlsx":
        return Response(await team_bulk.build_template_xlsx(db), media_type=_XLSX,
                        headers=_attachment("team-template.xlsx"))
    raise _err(422, "unknown_format")


@router.get("/{initiative_id}/people/bulk/export")
async def team_bulk_export(
    initiative_id: uuid.UUID, db: DbSession, format: str = "xlsx",
    actor: AuthContext = require_permission("initiatives", "change"),
):
    """The job's current team in the template layout — edit, re-upload."""
    await _bulk_job(db, initiative_id, actor)
    if format == "csv":
        rows = await team_bulk.export_rows(db, initiative_id)
        return Response(team_bulk.build_rows_csv(rows), media_type="text/csv",
                        headers=_attachment("team-export.csv"))
    if format == "xlsx":
        return Response(await team_bulk.build_export_xlsx(db, initiative_id),
                        media_type=_XLSX, headers=_attachment("team-export.xlsx"))
    raise _err(422, "unknown_format")


@router.post("/{initiative_id}/people/bulk/preview")
async def team_bulk_preview(
    initiative_id: uuid.UUID, request: Request, db: DbSession,
    actor: AuthContext = require_permission("initiatives", "change"),
) -> dict:
    await _bulk_job(db, initiative_id, actor)
    numbered, overrides, skip, _ = await _team_bulk_body(request)
    return await team_bulk.preview_rows(db, initiative_id, numbered,
                                        overrides=overrides, skip=skip)


@router.post("/{initiative_id}/people/bulk/commit")
async def team_bulk_commit(
    initiative_id: uuid.UUID, request: Request, db: DbSession,
    actor: AuthContext = require_permission("initiatives", "change"),
) -> dict:
    await _bulk_job(db, initiative_id, actor)
    if not request.headers.get("content-type", "").startswith("application/json"):
        raise _err(422, "invalid_json")
    numbered, overrides, skip, body = await _team_bulk_body(request)
    try:
        approved = team_bulk.parse_row_list(body.get("approved_updates"), "invalid_approved")
        return await team_bulk.commit_rows(
            db, actor.person.id, initiative_id, numbered, overrides=overrides, skip=skip,
            approved_updates=approved, source_label=str(body.get("source") or "upload"))
    except team_bulk.BulkImportError as exc:
        raise bulk_http_error(exc) from None


# ── assign workers from a template ──────────────────────────────────

async def _assign_job(db: DbSession, initiative_id: uuid.UUID, actor: AuthContext) -> None:
    """The team bulk gates, plus worker authority: the commit creates
    workers and edits existing people, so both preview and commit need
    workers:add and workers:change."""
    await _bulk_job(db, initiative_id, actor)
    if not (actor.access.can("workers", "add") and actor.access.can("workers", "change")):
        raise _err(403, "forbidden")


def _uuid_field(value: object) -> uuid.UUID:
    if not isinstance(value, str):
        raise assign_bulk.BulkImportError("invalid_json")
    try:
        return uuid.UUID(value)
    except ValueError:
        raise assign_bulk.BulkImportError("invalid_json") from None


async def _assign_body(request: Request) -> tuple[list, uuid.UUID, uuid.UUID, dict, dict]:
    """(numbered rows, partner id, site id, decisions, raw body). Multipart =
    a first file preview with `file`, `partner_id` and `site_id` (no
    decisions yet); JSON = a re-preview or commit that re-posts the
    preview's cells with the spreadsheet row numbers."""
    try:
        if request.headers.get("content-type", "").startswith("multipart/"):
            form = await request.form()
            upload = form.get("file")
            if upload is None or isinstance(upload, str):
                raise assign_bulk.BulkImportError("missing_file")
            partner_id = _uuid_field(form.get("partner_id"))
            site_id = _uuid_field(form.get("site_id"))
            numbered = assign_bulk.parse_upload(upload.filename or "", await upload.read())
            return numbered, partner_id, site_id, {}, {}
        body = await request.json()
        if not isinstance(body, dict):
            raise assign_bulk.BulkImportError("invalid_json")
        partner_id = _uuid_field(body.get("partner_id"))
        site_id = _uuid_field(body.get("site_id"))
        numbered = assign_bulk.number_posted_rows(body.get("rows"), body.get("row_numbers"))
        decisions = assign_bulk.parse_decisions(body.get("decisions"))
        return numbered, partner_id, site_id, decisions, body
    except assign_bulk.BulkImportError as exc:
        raise bulk_http_error(exc) from None
    except ValueError:
        raise _err(422, "invalid_json") from None


async def _assign_partner_site(db: DbSession, partner_id: uuid.UUID, site_id: uuid.UUID) -> None:
    partner = await db.get(Partner, partner_id)
    if partner is None:
        raise _err(404, "partner_not_found")
    if partner.archived_at is not None:
        raise _err(409, "partner_archived")
    site = await db.get(Site, site_id)
    if site is None:
        raise _err(404, "site_not_found")
    if site.archived_at is not None:
        raise _err(409, "site_archived")


@router.post("/{initiative_id}/people/assign/preview")
async def assign_preview(
    initiative_id: uuid.UUID, request: Request, db: DbSession,
    actor: AuthContext = require_permission("initiatives", "change"),
) -> dict:
    await _assign_job(db, initiative_id, actor)
    numbered, partner_id, site_id, decisions, _ = await _assign_body(request)
    await _assign_partner_site(db, partner_id, site_id)
    return await assign_bulk.preview_rows(
        db, initiative_id, partner_id, site_id, numbered, actor_id=actor.person.id,
        actor_rank=actor.access.max_rank, decisions=decisions)


@router.post("/{initiative_id}/people/assign/commit")
async def assign_commit(
    initiative_id: uuid.UUID, request: Request, db: DbSession,
    actor: AuthContext = require_permission("initiatives", "change"),
) -> dict:
    await _assign_job(db, initiative_id, actor)
    if not request.headers.get("content-type", "").startswith("application/json"):
        raise _err(422, "invalid_json")
    numbered, partner_id, site_id, decisions, body = await _assign_body(request)
    await _assign_partner_site(db, partner_id, site_id)
    try:
        return await assign_bulk.commit_rows(
            db, actor.person.id, initiative_id, partner_id, site_id, numbered,
            actor_rank=actor.access.max_rank, decisions=decisions,
            source_label=str(body.get("source") or "upload"))
    except assign_bulk.BulkImportError as exc:
        raise bulk_http_error(exc) from None


async def _get_assignment(db: DbSession, assoc_id: uuid.UUID,
                          actor: AuthContext) -> InitiativePerson:
    """The child id alone says nothing about who may touch it — resolve
    the PARENT through the scoping loader so a row on an out-of-scope
    initiative reads as 404, exactly like the initiative itself."""
    assoc = await db.get(InitiativePerson, assoc_id)
    if assoc is None:
        raise _err(404, "assignment_not_found")
    await _require_parent_in_scope(db, assoc.initiative_id, actor,
                                   "assignment_not_found")
    return assoc


@router.patch("/people/{assoc_id}", response_model=InitiativePersonRow)
async def update_initiative_person(
    assoc_id: uuid.UUID,
    body: InitiativePersonUpdateIn,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "change"),
) -> InitiativePersonRow:
    assoc = await _get_assignment(db, assoc_id, actor)
    _require_global(actor)
    data = body.model_dump(exclude_unset=True)
    await _check_person_refs(db, data)

    fields = list(data.keys())
    before = snapshot(assoc, fields)
    for field, value in data.items():
        setattr(assoc, field, value)
    changes = diff(before, snapshot(assoc, fields))
    if changes:
        assoc.updated_at = datetime.now(UTC)
        audit(db, actor_id=actor.person.id, entity_type="initiative",
              entity_id=str(assoc.initiative_id), action="person_update",
              changes=changes)
    await db.commit()
    rows = await _people_rows(db, assoc.initiative_id, actor)
    return next(r for r in rows if r.id == assoc_id)


@router.delete("/people/{assoc_id}", status_code=204)
async def remove_initiative_person(
    assoc_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "change"),
) -> None:
    assoc = await _get_assignment(db, assoc_id, actor)
    _require_global(actor)
    initiative_id = assoc.initiative_id
    person_id = assoc.person_id
    await db.delete(assoc)
    await learning_assign.cancel_for_removed(db, initiative_id, person_id)
    audit(db, actor_id=actor.person.id, entity_type="initiative",
          entity_id=str(initiative_id), action="person_remove",
          changes={"person_id": {"from": str(person_id), "to": None}})
    await db.commit()


# Advisory-lock key serializing all link-graph mutations (one key for the
# whole graph, not per edge pair: two concurrent inserts of *different*
# edges can still close a cycle through existing links).
LINK_GRAPH_LOCK_KEY = 0x696E6C6B  # "inlk"


async def _link_exists(db: DbSession, parent_id: uuid.UUID,
                       child_id: uuid.UUID) -> bool:
    return await db.scalar(select(InitiativeLink.id).where(
        InitiativeLink.parent_id == parent_id,
        InitiativeLink.child_id == child_id)) is not None


@router.get("/{initiative_id}/links", response_model=InitiativeLinksOut)
async def list_initiative_links(
    initiative_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "view"),
) -> InitiativeLinksOut:
    await _get_initiative(db, initiative_id, actor)
    children, parents = await _link_rows(db, initiative_id, actor)
    return InitiativeLinksOut(children=children, parents=parents)


@router.post("/{initiative_id}/links", response_model=InitiativeDetailOut,
             status_code=201)
async def add_initiative_link(
    initiative_id: uuid.UUID,
    body: InitiativeLinkAddIn,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "change"),
) -> InitiativeDetailOut:
    initiative = await _get_initiative(db, initiative_id, actor)
    if body.child_id == initiative_id:
        raise _err(422, "self_link")
    # the child is resolved through the SAME scoping loader as the parent —
    # an out-of-scope child must not be confirmed to exist, let alone
    # linked. It keeps the route's existing 422 `initiative_not_found`
    # shape, so a foreign child looks exactly like a nonexistent one.
    try:
        await _get_initiative(db, body.child_id, actor)
    except HTTPException:
        raise _err(422, "initiative_not_found") from None
    _require_global(actor)
    # serialize check+insert against concurrent link adds — two in-flight
    # inserts can each pass the cycle check below and jointly close a cycle;
    # the xact lock releases on commit/rollback (get_db rolls back on error)
    await db.execute(select(func.pg_advisory_xact_lock(LINK_GRAPH_LOCK_KEY)))
    if await _link_exists(db, initiative_id, body.child_id):
        raise _err(409, "duplicate_link")
    # one parent per child: the list and timeline render a strict tree, and
    # a UI-only guard could be bypassed. Legacy multi-parent rows (none
    # exist) are tolerated by the readers; new ones are refused here.
    # Excludes THIS parent so re-adding the exact same edge still falls
    # through to the duplicate_link paths above/below (pre-check and, on a
    # race, the IntegrityError catch) instead of being masked by this check.
    if await db.scalar(select(InitiativeLink.id)
                       .where(InitiativeLink.child_id == body.child_id,
                              InitiativeLink.parent_id != initiative_id)
                       .limit(1)):
        raise _err(409, "already_has_parent")
    # cycle: the proposed child must not already be an ancestor of parent
    if body.child_id in await ancestor_ids(db, initiative_id):
        raise _err(422, "circular_link")
    db.add(InitiativeLink(parent_id=initiative_id,
                          **body.model_dump(exclude_none=True)))
    initiative.updated_at = datetime.now(UTC)
    audit(db, actor_id=actor.person.id, entity_type="initiative",
          entity_id=str(initiative_id), action="link_add",
          changes={"child_id": {"from": None, "to": str(body.child_id)}})
    try:
        await db.commit()
    except IntegrityError:
        # defense-in-depth: initiative_links_uniq fired despite the lock
        # (e.g. an edge written outside this route)
        await db.rollback()
        raise _err(409, "duplicate_link") from None
    return await _detail(db, initiative, actor)


async def _get_link(db: DbSession, link_id: uuid.UUID,
                    actor: AuthContext) -> InitiativeLink:
    """Scope-checked on the PARENT side (the edge belongs to the parent —
    that is the initiative every link audit row is filed against)."""
    link = await db.get(InitiativeLink, link_id)
    if link is None:
        raise _err(404, "link_not_found")
    await _require_parent_in_scope(db, link.parent_id, actor, "link_not_found")
    return link


@router.patch("/links/{link_id}", response_model=InitiativeLinkRow)
async def update_initiative_link(
    link_id: uuid.UUID,
    body: InitiativeLinkUpdateIn,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "change"),
) -> InitiativeLinkRow:
    link = await _get_link(db, link_id, actor)
    _require_global(actor)
    data = body.model_dump(exclude_unset=True)
    fields = list(data.keys())
    before = snapshot(link, fields)
    for field, value in data.items():
        setattr(link, field, value)
    changes = diff(before, snapshot(link, fields))
    if changes:
        audit(db, actor_id=actor.person.id, entity_type="initiative",
              entity_id=str(link.parent_id), action="link_update",
              changes=changes)
    await db.commit()
    children, _ = await _link_rows(db, link.parent_id, actor)
    return next(r for r in children if r.id == link_id)


@router.delete("/links/{link_id}", status_code=204)
async def remove_initiative_link(
    link_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "change"),
) -> None:
    link = await _get_link(db, link_id, actor)
    _require_global(actor)
    parent_id, child_id = link.parent_id, link.child_id
    await db.delete(link)
    audit(db, actor_id=actor.person.id, entity_type="initiative",
          entity_id=str(parent_id), action="link_remove",
          changes={"child_id": {"from": str(child_id), "to": None}})
    await db.commit()


# ── move assets ────────────────────────────────────────────────────
# Per-move asset roster (V2 moves_assets_list parity). Assets reach a move
# only via the future bulk-import script or dev seeding — no interactive
# picker, ever (design decision). This route exposes the attach endpoint
# for that script plus the roster CRUD the Full Details page needs.

NULLABLE_TEXT_ASSET_FIELDS = (
    "priority_wave", "disposition", "owner", "source_rack",
    "source_position", "source_pod", "destination_rack",
    "destination_position", "destination_pod", "cable_info",
)


async def _initiative_asset_rows(
    db: DbSession, initiative_id: uuid.UUID, actor: AuthContext,
) -> list[InitiativeAssetOut]:
    query = (
        select(InitiativeAsset, Asset)
        .join(Asset, Asset.id == InitiativeAsset.asset_id)
        .where(InitiativeAsset.initiative_id == initiative_id)
        .order_by(InitiativeAsset.priority_wave.nullslast(),
                  natural(Asset.serial_number)))
    # client groups: a restricted login sees only its groups' rows (never
    # leaning on an assets grant — the roster needs initiatives:view alone)
    row_cond = roster_row_condition(actor.access)
    if row_cond is not None:
        query = query.where(row_cond)
    rows = (await db.execute(query)).all()
    # one merged vocabulary (0022) labels both the roster row's own
    # status and the embedded asset's status
    statuses = {s.key: (s.label, s.color) for s in await db.scalars(
        select(StatusValue).where(StatusValue.record_type == "asset"))}
    model_ids = {a.model_id for _, a in rows if a.model_id}
    models = {m.id: m for m in await db.scalars(
        select(AssetModel).where(AssetModel.id.in_(model_ids)))} \
        if model_ids else {}
    cat_keys = {m.category for m in models.values() if m.category}
    categories = {c.key: c for c in await db.scalars(
        select(AssetCategory).where(AssetCategory.key.in_(cat_keys)))} \
        if cat_keys else {}
    client_ids = {a.client_id for _, a in rows if a.client_id}
    clients = dict((await db.execute(
        select(Client.id, Client.name).where(Client.id.in_(client_ids))
    )).all()) if client_ids else {}
    places = await asset_placements(
        db, [a.id for _, a in rows], actor.access, actor.person.id)

    out = []
    for ia, asset in rows:
        place = places.get(asset.id)
        s_label, s_color = statuses.get(ia.status, (ia.status, "#51606f"))
        a_label, a_color = statuses.get(asset.status,
                                        (asset.status, "#51606f"))
        model = models.get(asset.model_id)
        cat = categories.get(model.category) if model and model.category else None
        out.append(InitiativeAssetOut(
            id=ia.id, asset_id=ia.asset_id,
            priority_wave=ia.priority_wave, disposition=ia.disposition,
            owner=ia.owner, source_rack=ia.source_rack,
            source_ru=ia.source_ru, source_verified=ia.source_verified,
            source_position=ia.source_position,
            source_pod=ia.source_pod,
            destination_rack=ia.destination_rack,
            destination_ru=ia.destination_ru,
            destination_verified=ia.destination_verified,
            destination_position=ia.destination_position,
            destination_pod=ia.destination_pod,
            cable_info=ia.cable_info, vendor_involved=ia.vendor_involved,
            status=ia.status, status_label=s_label, status_color=s_color,
            created_at=ia.created_at, updated_at=ia.updated_at,
            ft_updated_at=ia.ft_updated_at,
            ft_location_changed=ia.ft_location_changed,
            ft_changes=ia.ft_changes, ft_flagged=is_flagged(ia.ft_changes),
            asset=InitiativeAssetSummary(
                id=asset.id, legacy_id=asset.legacy_id,
                serial_number=asset.serial_number, name=asset.name,
                rfid_tag=asset.rfid_tag,
                pod_number=asset.pod_number,
                model_make=model.make if model else None,
                model_name=model.model if model else None,
                ru_size=model.ru_size if model else None,
                model_form_factor=model.form_factor if model else None,
                model_category=cat.key if cat else None,
                model_category_label=cat.label if cat else None,
                model_category_color=cat.color if cat else None,
                location_detail=asset.location_detail,
                client_name=clients.get(asset.client_id),
                status=asset.status, status_label=a_label,
                status_color=a_color,
                container_id=place.container_id if place else None,
                container_name=place.container_name if place else None,
                truck_id=place.truck_id if place else None,
                truck_name=place.truck_name if place else None)))
    return out


@router.get("/{initiative_id}/assets", response_model=list[InitiativeAssetOut])
async def list_initiative_assets(
    initiative_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "view"),
) -> list[InitiativeAssetOut]:
    await _get_initiative(db, initiative_id, actor)
    return await _initiative_asset_rows(db, initiative_id, actor)


@router.get("/{initiative_id}/asset-totals", response_model=AssetTotalsOut)
async def initiative_asset_totals(
    initiative_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "view"),
) -> AssetTotalsOut:
    """True roster counts for the move: every row, whatever groups the
    actor sees (the list itself may be shorter for a restricted login)."""
    await _get_initiative(db, initiative_id, actor)
    counts = dict((await db.execute(
        select(InitiativeAsset.status, func.count())
        .where(InitiativeAsset.initiative_id == initiative_id)
        .group_by(InitiativeAsset.status))).all())
    return AssetTotalsOut(total=sum(counts.values()), by_status=counts)


async def _already_attached(
    db: DbSession, initiative_id: uuid.UUID, asset_ids: list[uuid.UUID],
) -> set[uuid.UUID]:
    return set(await db.scalars(select(InitiativeAsset.asset_id).where(
        InitiativeAsset.initiative_id == initiative_id,
        InitiativeAsset.asset_id.in_(asset_ids))))


@router.post("/{initiative_id}/assets", response_model=list[InitiativeAssetOut],
             status_code=201)
async def add_initiative_assets(
    initiative_id: uuid.UUID,
    body: InitiativeAssetsAddIn,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "change"),
) -> list[InitiativeAssetOut]:
    initiative = await _get_initiative(db, initiative_id, actor)
    _require_global(actor)
    if initiative.initiative_type != "move":
        raise _err(422, "not_a_move")
    ids = list(dict.fromkeys(body.asset_ids))  # dedupe, keep order
    if not ids:
        raise _err(422, "asset_ids_required")
    found = set(await db.scalars(select(Asset.id).where(Asset.id.in_(ids))))
    if missing := [i for i in ids if i not in found]:
        raise _err(422, "assets_not_found",
                   asset_ids=[str(i) for i in missing])

    already = await _already_attached(db, initiative_id, ids)
    if already:
        raise _err(409, "assets_already_on_initiative",
                   asset_ids=[str(i) for i in ids if i in already])

    for asset_id in ids:
        db.add(InitiativeAsset(initiative_id=initiative_id, asset_id=asset_id,
                               added_by=actor.person.id))
    initiative.updated_at = datetime.now(UTC)
    audit(db, actor_id=actor.person.id, entity_type="initiative",
          entity_id=str(initiative_id), action="asset_add",
          changes={"asset_ids": {"from": None,
                                 "to": [str(i) for i in ids]}})
    try:
        await db.commit()
    except IntegrityError:
        # lost the check-then-insert race against a concurrent attach of
        # the same (initiative, asset) pair — initiative_assets_uniq fired
        await db.rollback()
        raise _err(409, "assets_already_on_initiative") from None
    return await _initiative_asset_rows(db, initiative_id, actor)


@router.post("/{initiative_id}/assets/recheck-placement",
             response_model=PlacementRecheckOut)
async def recheck_initiative_placement(
    initiative_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "change"),
) -> PlacementRecheckOut:
    """Run the placement rule over the whole destination roster and restate
    the three placement statuses (loaded_in_system / location_collision /
    orphan_node). Rows that have progressed past those are never touched.
    The importer runs the same function after every commit pass; this is
    the way to clear stale flags without re-uploading the file."""
    initiative = await _get_initiative(db, initiative_id, actor)
    _require_global(actor)
    if initiative.initiative_type != "move":
        raise _err(422, "not_a_move")
    result = await recheck_placement(db, initiative_id)
    # a re-check that restated nothing is not a change to the initiative
    if result["collisions"] + result["orphans"] + result["cleared"] > 0:
        initiative.updated_at = datetime.now(UTC)
    audit(db, actor_id=actor.person.id, entity_type="initiative",
          entity_id=str(initiative_id), action="placement_recheck",
          changes=result)
    await db.commit()
    return PlacementRecheckOut(**result)


async def _get_initiative_asset(db: DbSession, assoc_id: uuid.UUID,
                                actor: AuthContext) -> InitiativeAsset:
    assoc = await db.get(InitiativeAsset, assoc_id)
    if assoc is None:
        raise _err(404, "asset_assignment_not_found")
    await _require_parent_in_scope(db, assoc.initiative_id, actor,
                                   "asset_assignment_not_found")
    return assoc


def _parse_ru(value: object) -> Decimal | None:
    if value is None:
        return None
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise _err(422, "invalid_ru") from None
    if not parsed.is_finite():
        raise _err(422, "invalid_ru") from None
    return parsed


async def _check_asset_status(db: DbSession, data: dict) -> None:
    if "status" in data and (data["status"] is None or await db.scalar(
        select(StatusValue).where(
            StatusValue.record_type == "asset",
            StatusValue.key == data["status"])) is None):
        raise _err(422, "unknown_status")


@router.patch("/assets/{assoc_id}", response_model=InitiativeAssetOut)
async def update_initiative_asset(
    assoc_id: uuid.UUID,
    body: InitiativeAssetUpdateIn,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "change"),
) -> InitiativeAssetOut:
    assoc = await _get_initiative_asset(db, assoc_id, actor)
    _require_global(actor)
    data = body.model_dump(exclude_unset=True)
    for field in ("source_ru", "destination_ru"):
        if field in data:
            data[field] = _parse_ru(data[field])
    for field in NULLABLE_TEXT_ASSET_FIELDS:
        if data.get(field) == "":
            data[field] = None
    await _check_asset_status(db, data)
    if data.get("status", assoc.status) != assoc.status:
        # The rules this status sets off may write the asset. Lock it before
        # the roster row, as a scan and an import do (status_rules/catalog.py
        # lock_rows), so neither can hold what the other waits for.
        await db.scalar(select(Asset).where(Asset.id == assoc.asset_id)
                        .with_for_update(key_share=True))

    fields = list(data.keys())
    before = snapshot(assoc, fields)
    for field, value in data.items():
        setattr(assoc, field, value)
    changes = diff(before, snapshot(assoc, fields))
    if changes:
        assoc.updated_at = datetime.now(UTC)
        audit(db, actor_id=actor.person.id, entity_type="initiative",
              entity_id=str(assoc.initiative_id), action="asset_update",
              changes=changes)
    if "owner" in changes:
        await db.flush()
        await rematch_rows(db, [assoc.id])
    if not changes.keys().isdisjoint(LOCATION_FIELDS):
        await queue_location_refresh(db, assoc.initiative_id, [assoc.asset_id])
    if "status" in changes:
        # A status edit is a scan event: record it and run the rules
        # engine here, anchored to THIS initiative. A failing rule rolls
        # the whole edit back — history and dependent fields never drift.
        asset = await db.get(Asset, assoc.asset_id)
        if asset is not None:
            try:
                await record_status_edit(db, assoc=assoc, asset=asset,
                                         status=assoc.status,
                                         actor_person_id=actor.person.id)
            except RuleExecutionError as err:
                await db.rollback()
                logger.warning(
                    "initiative asset %s: rule %r failed on status edit: %s",
                    assoc_id, err.rule_name, err)
                await stamp_rule_failure(err)
                # The dialog shows "Rule 'X' failed: {reason}". The database's
                # own words are for the log and the rule's execution.
                raise _err(409, "rule_failed", rule_name=err.rule_name,
                           reason=RULE_FAILED_REASON) from err
    await db.commit()
    rows = await _initiative_asset_rows(db, assoc.initiative_id, actor)
    return next(r for r in rows if r.id == assoc_id)


@router.delete("/assets/{assoc_id}", status_code=204)
async def remove_initiative_asset(
    assoc_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "change"),
) -> None:
    assoc = await _get_initiative_asset(db, assoc_id, actor)
    _require_global(actor)
    initiative_id = assoc.initiative_id
    asset_id = assoc.asset_id
    await db.delete(assoc)
    audit(db, actor_id=actor.person.id, entity_type="initiative",
          entity_id=str(initiative_id), action="asset_remove",
          changes={"asset_id": {"from": str(asset_id), "to": None}})
    await db.commit()


# ── move-assets bulk import jobs ───────────────────────────────────
# The API only creates job rows and serves status; the separate
# import-worker process (serversherpa import-worker) claims queued rows
# and does all parsing and writing — imports never affect API readiness.

IMPORT_EXTENSIONS = (".csv", ".xlsx", ".xls")
MAKE_MODEL_MODES = ("fuzzy", "force", "hybrid")


async def _get_import_job(db: DbSession, job_id: uuid.UUID,
                          actor: AuthContext) -> ImportJob:
    job = await db.get(ImportJob, job_id)
    if job is None or job.kind != "move_assets":
        raise _err(404, "import_job_not_found")
    if job.initiative_id is None:
        # a Create-a-move-in-steps file check: there is no move to scope
        # it by, so it belongs to whoever uploaded it (like its draft)
        if job.created_by != actor.person.id:
            raise _err(404, "import_job_not_found")
        return job
    await _require_parent_in_scope(db, job.initiative_id, actor,
                                   "import_job_not_found")
    return job


def _require_move_job(job: ImportJob) -> None:
    """A move-setup file check has no move to import into — its rows are
    written only by the move setup's own create."""
    if job.initiative_id is None:
        raise _err(409, "check_only")


@router.post("/{initiative_id}/assets/import-jobs",
             response_model=ImportJobOut, status_code=201)
async def create_move_asset_import_job(
    initiative_id: uuid.UUID,
    db: DbSession,
    file: UploadFile = File(...),
    make_model_mode: str = Form("fuzzy"),
    generate_serials: bool = Form(False),
    ft: str | None = Form(None),
    actor: AuthContext = require_permission("initiatives", "change"),
) -> ImportJob:
    initiative = await _get_initiative(db, initiative_id, actor)
    _require_global(actor)
    if initiative.initiative_type != "move":
        raise _err(422, "not_a_move")
    if make_model_mode not in MAKE_MODEL_MODES:
        raise _err(422, "invalid_make_model_mode")
    filename = file.filename or "upload.csv"
    if not filename.lower().endswith(IMPORT_EXTENSIONS):
        raise _err(422, "unsupported_file")
    content = await file.read()
    if len(content) > MAX_BYTES:
        raise _err(422, "file_too_large", limit=MAX_BYTES)
    if not content:
        raise _err(422, "empty_file")
    try:
        # before anything is stored: a raw F-T holds columns we never keep
        sent = ft_matches.read_field(ft)
        await asyncio.to_thread(check_upload, filename, content)
    except ImportFileError as exc:
        raise _err(422, exc.code, **exc.extra) from None

    job = ImportJob(
        kind="move_assets", initiative_id=initiative_id,
        created_by=actor.person.id, filename=filename,
        options={"make_model_mode": make_model_mode,
                 "generate_serials": generate_serials,
                 **ft_matches.job_options(sent)})
    db.add(job)
    await db.flush()
    # the key is ours, never the uploader's: a name like "../../x.csv"
    # would otherwise steer where the bytes land in object storage. The
    # extension is one of IMPORT_EXTENSIONS (validated above) and the
    # original name survives on job.filename, which is what the worker
    # and the UI actually read.
    key = (f"import-jobs/{initiative_id}/{job.id}/"
           f"{job.id}{PurePosixPath(filename).suffix.lower()}")
    await put_object(key, content,
                     file.content_type or "application/octet-stream")
    job.file_key = key
    if sent is not None and sent.matches is not None:
        # not an edit of the move: updated_at stays
        initiative.ft_matches = ft_matches.merge(
            initiative.ft_matches, sent.matches.model_dump(),
            person_id=actor.person.id, now=datetime.now(UTC))
    audit(db, actor_id=actor.person.id, entity_type="initiative",
          entity_id=str(initiative_id), action="asset_import_job_create",
          changes={"job_id": {"from": None, "to": str(job.id)},
                   "filename": {"from": None, "to": filename}})
    await db.commit()
    return job


@router.get("/{initiative_id}/assets/ft-matches")
async def get_move_ft_matches(
    initiative_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "change"),
) -> dict | None:
    """The From-To column matches saved with the move's uploads, or null."""
    initiative = await _get_initiative(db, initiative_id, actor)
    _require_global(actor)
    if initiative.initiative_type != "move":
        raise _err(422, "not_a_move")
    return initiative.ft_matches


@router.get("/assets/import-jobs/{job_id}", response_model=ImportJobOut)
async def get_move_asset_import_job(
    job_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "change"),
) -> ImportJob:
    # read-only status poll: scope-checked first (a foreign id reads as 404),
    # then global like every other import route: the results name the clients
    # that own flagged serials
    job = await _get_import_job(db, job_id, actor)
    _require_global(actor)
    return job


@router.post("/assets/import-jobs/{job_id}/commit",
             response_model=ImportJobOut)
async def commit_move_asset_import_job(
    job_id: uuid.UUID,
    db: DbSession,
    body: ImportCommitIn | None = None,
    actor: AuthContext = require_permission("initiatives", "change"),
) -> ImportJob:
    job = await _get_import_job(db, job_id, actor)
    _require_global(actor)
    _require_move_job(job)
    if job.phase != "validate" or job.status != "completed":
        raise _err(409, "job_not_ready")
    # the check ran against the move's client at the time; if the move has
    # changed hands since, its conflicts (and Continue's target) are wrong
    check_client = ((job.results or {}).get("summary") or {}).get("client_id")
    move_client = await db.scalar(
        select(Initiative.client_id).where(Initiative.id == job.initiative_id))
    if check_client != (str(move_client) if move_client else None):
        raise _err(409, "check_stale_client")
    # every distinct serial the check flagged as another client's needs a
    # choice; each is stored with the owner the check saw (a Continue
    # applies only while the serial still belongs to that client)
    try:
        stored = stored_choices(body.client_choices if body else None,
                                (job.results or {}).get("details"))
    except ChoiceError as exc:
        if exc.serials is not None:
            raise _err(422, exc.code, serials=exc.serials) from None
        raise _err(422, exc.code) from None
    # ALWAYS replace the stored choices with this job's own flagged serials
    # ({} when none): choices inherited or left from an earlier attempt must
    # never apply to a conflict that first appears at commit time (that row
    # is skipped without a fresh decision). Reassign, never mutate in place.
    # check_client_id lets the worker repeat the stale-client guard. The
    # import is a new run: the check's re-queue count does not carry over.
    job.options = {**without_worker_keys(job.options), "client_choices": stored,
                   "check_client_id": check_client}
    job.phase = "commit"
    job.committed_by = actor.person.id      # not always the uploader: the worker tells both
    job.status = "queued"
    job.processed_rows = 0
    job.created_count = 0
    job.updated_count = 0
    job.error_count = 0
    job.results = None
    job.cancel_requested = False
    job.started_at = None
    job.finished_at = None
    audit(db, actor_id=actor.person.id, entity_type="initiative",
          entity_id=str(job.initiative_id), action="asset_import_commit",
          changes={"job_id": {"from": None, "to": str(job.id)}})
    await db.commit()
    return job


@router.post("/assets/import-jobs/{job_id}/cancel",
             response_model=ImportJobOut)
async def cancel_move_asset_import_job(
    job_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "change"),
) -> ImportJob:
    job = await _get_import_job(db, job_id, actor)
    _require_global(actor)
    if job.status in ("completed", "failed", "cancelled"):
        raise _err(409, "job_already_finished")
    job.cancel_requested = True
    if job.status == "queued":       # never claimed — cancel immediately
        job.status = "cancelled"
        job.finished_at = datetime.now(UTC)
    await db.commit()
    return job


@router.post("/assets/import-jobs/{job_id}/reprocess",
             response_model=ImportJobOut, status_code=201)
async def reprocess_move_asset_import_job(
    job_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("initiatives", "change"),
) -> ImportJob:
    """Re-run ONLY the rows the parent flagged for review, as a fresh
    child job over the same stored file — full validate -> commit loop.
    The parent is never mutated; reprocessing twice makes two children."""
    parent = await _get_import_job(db, job_id, actor)
    _require_global(actor)
    _require_move_job(parent)
    if parent.status != "completed":
        raise _err(409, "job_not_ready")
    details = (parent.results or {}).get("details") or []
    review_rows = sorted(d["row"] for d in details
                         if d.get("status") == "review")
    if not review_rows:
        raise _err(409, "no_review_rows")
    child = ImportJob(
        kind=parent.kind, initiative_id=parent.initiative_id,
        created_by=actor.person.id, filename=parent.filename,
        file_key=parent.file_key,
        options={**{k: v for k, v in without_worker_keys(parent.options).items()
                    if k not in ("client_choices", "check_client_id")},
                 "only_rows": review_rows,
                 "reprocess_of": str(parent.id)},
        phase="validate", status="queued")
    db.add(child)
    await db.flush()
    audit(db, actor_id=actor.person.id, entity_type="initiative",
          entity_id=str(parent.initiative_id), action="asset_import_reprocess",
          changes={"job_id": {"from": None, "to": str(child.id)},
                   "reprocess_of": str(parent.id),
                   "only_rows": len(review_rows)})
    await db.commit()
    return child


@router.get("/assets/import-template")
async def move_asset_import_template(
    actor: CurrentUser,
    format: str = "csv",
):
    # Import assets needs initiatives:change, Create a move in steps only add
    if not (actor.access.can("initiatives", "change")
            or actor.access.can("initiatives", "add")):
        raise _err(403, "forbidden")
    # not a write, but it exists only to feed the (now global-only) import
    # flow — keep the same anchor so the whole surface moves together
    _require_global(actor)
    if format == "csv":
        return Response(
            build_template_csv(), media_type="text/csv",
            headers={"Content-Disposition":
                     'attachment; filename="move-assets-template.csv"'})
    if format == "xlsx":
        return Response(
            build_template_xlsx(),
            media_type="application/vnd.openxmlformats-officedocument"
                       ".spreadsheetml.sheet",
            headers={"Content-Disposition":
                     'attachment; filename="move-assets-template.xlsx"'})
    if format == "json":
        return {"columns": template_columns()}
    raise _err(422, "unknown_format")
