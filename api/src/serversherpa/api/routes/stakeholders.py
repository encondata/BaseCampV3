"""Stakeholders — clients and partners. One implementation, two org types:
the tables share their shape, and contacts are scoped role grants
(client role @ client, vendor role @ partner) so people↔org linkage
rides the existing person_roles machinery.

A contact's role counts only at its own organization (SS-675): what they
may do to one, and which of its contacts they outrank, comes from the role
they hold there (`_get_org`, `_check_rank`), never from one held at another.
"""

import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import and_, delete, func, literal, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.access.resolver import can_touch_rank
from serversherpa.access.role_mix import RoleMixError, assert_no_client_worker_mix, holds_worker
from serversherpa.access.scope import scope_conditions
from serversherpa.api.deps import AuthContext, DbSession, require_permission
from serversherpa.api.schemas import (
    AssetTotalsOut,
    ClientActivityItem,
    ClientActivityOut,
    ContactAddIn,
    ContactItem,
    ContactUpdateIn,
    ExternalDirectoryOut,
    ExternalLinkItem,
    ExternalPersonItem,
    ManagerRef,
    OrgCreateIn,
    OrgItem,
    OrgUpdateIn,
    PartnerItem,
    PersonListItem,
    WorkerItem,
)
from serversherpa.clientgroups.service import lock_clients
from serversherpa.db.models import (
    Asset,
    Client,
    ClientContactGroup,
    ClientGroup,
    ContactProfile,
    Partner,
    Person,
    PersonRole,
    ProcessedScan,
    Role,
    Site,
    StatusValue,
    UserAccount,
    WorkerProfile,
)
from serversherpa.db.ordering import natural
from serversherpa.services.audit import audit, diff, snapshot
from serversherpa.services.move_password import KIOSK_MOVE_SOURCE
from serversherpa.services.storage import presign_get
from serversherpa.status.labels import (
    level_colors, level_fields, status_fields, status_labels,
)


# Advisory-lock key serializing partner-parent changes (one key for the whole
# hierarchy, not per partner: two concurrent PATCHes of *different* partners
# can still close a loop through existing parents). Distinct from the
# initiative link graph's key.
PARTNER_GRAPH_LOCK_KEY = 0x70747068  # "ptph"
_PARENT_WALK_LIMIT = 100


def _err(status: int, code: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, **extra})


def _normalize_functions(raw: list[str]) -> list[str]:
    """Trim, drop empties, dedupe case-insensitively (order-preserving,
    first-seen casing kept — matches the TagInput's own dedupe), and
    enforce the per-tag length cap and total-tag cap — 422
    invalid_functions beyond."""
    out: list[str] = []
    seen: set[str] = set()
    for tag in raw:
        t = tag.strip()
        if not t or len(t) > 40:
            raise _err(422, "invalid_functions")
        key = t.lower()
        if key not in seen:
            seen.add(key)
            out.append(t)
    if len(out) > 12:
        raise _err(422, "invalid_functions")
    return out


def _make_org_router(  # noqa: C901 — one cohesive factory beats two copies
    *, prefix: str, model: type, contact_role: str, scope_col: str,
    resource: str,
) -> APIRouter:
    router = APIRouter(prefix=prefix, tags=[prefix.strip("/")])
    is_partner = model is Partner
    entity_type = "partner" if is_partner else "client"
    # contact_role is the viewer-tier role name ("client_viewer" /
    # "vendor_viewer") — derive the owner/admin/viewer sibling role names
    # from it so "contact" always means "holds any of the three".
    _prefix = contact_role.rsplit("_", 1)[0]
    # Individual (a restricted, chip-scoped client login) is a client-only tier.
    tier_roles = {tier: f"{_prefix}_{tier}" for tier in
                  ("owner", "admin", "viewer") + (() if is_partner else ("individual",))}
    tier_role_names = list(tier_roles.values())

    def _tier_of(role_name: str) -> str:
        return role_name.rsplit("_", 1)[-1]

    async def _target_rank_at(db: AsyncSession, org_id: uuid.UUID,
                              person_id: uuid.UUID) -> int:
        """The highest rank among the person's active roles that are tied to
        this organization or to none (staff, worker). A contact role at
        another organization doesn't count here."""
        return (await db.scalar(
            select(func.max(Role.rank))
            .join(PersonRole, PersonRole.role == Role.name)
            .where(PersonRole.person_id == person_id,
                   PersonRole.revoked_at.is_(None),
                   or_(getattr(PersonRole, scope_col) == org_id,
                       and_(PersonRole.client_id.is_(None),
                            PersonRole.partner_id.is_(None)))))) or 0

    async def _check_rank(
        db: AsyncSession, actor: AuthContext, org_id: uuid.UUID,
        person_id: uuid.UUID, role_name: str | None = None,
    ) -> None:
        """The actor's rank is the one they hold at this organization
        (`rank_at`; a global actor's highest). The target's also counts
        their roles tied to no organization (`_target_rank_at`), so a staff
        member stays out of a contact's reach. The target-person check always
        applies; the new-role check only applies when a role_name is given
        (i.e. a tier is changing — metadata-only edits skip it per the design
        spec, and a removal gives no new role)."""
        actor_rank = actor.access.rank_at(org_id)
        if role_name is not None:
            role = await db.get(Role, role_name)
            if role is None or not can_touch_rank(actor_rank, role.rank):
                raise _err(403, "rank_too_low")
        if not can_touch_rank(actor_rank, await _target_rank_at(db, org_id, person_id)):
            raise _err(403, "rank_too_low")

    async def _get_org(db: AsyncSession, org_id: uuid.UUID, actor: AuthContext,
                       action: str):
        """The organization, for a route that does `action` to it. 404 when
        the actor can't view it (or it isn't there), then 403 `forbidden`
        when they can but their role there doesn't grant `action`: the
        route's own guard only knows that some role of theirs does."""
        org = await db.get(model, org_id)
        if org is None:
            raise _err(404, "org_not_found")
        cond = scope_conditions(resource, actor.access, actor.person.id)
        if cond is not None:
            visible = await db.scalar(
                select(model.id).where(model.id == org_id, cond))
            if visible is None:
                raise _err(404, "org_not_found")
        if not actor.access.can_at(resource, action, org_id):
            raise _err(403, "forbidden")
        return org

    def _tier_role(tier: str) -> str:
        if tier not in tier_roles:
            raise _err(422, "tier_not_for_partners")
        return tier_roles[tier]

    async def _chip_ids(db: AsyncSession, org_id: uuid.UUID,
                        person_ids: list[uuid.UUID]) -> dict:
        out: dict[uuid.UUID, list[uuid.UUID]] = {}
        if is_partner or not person_ids:
            return out
        rows = (await db.execute(
            select(ClientContactGroup.person_id, ClientContactGroup.group_id)
            .where(ClientContactGroup.client_id == org_id,
                   ClientContactGroup.person_id.in_(person_ids))
            .order_by(ClientContactGroup.group_id))).all()
        for pid, gid in rows:
            out.setdefault(pid, []).append(gid)
        return out

    async def _is_restricted(db: AsyncSession, org_id: uuid.UUID,
                             person_id: uuid.UUID, role: str) -> bool:
        """Individual at this client, or holding any group chip here — a
        client login must not lift a restriction staff set."""
        if is_partner:
            return False
        if _tier_of(role) == "individual":
            return True
        return await db.scalar(select(ClientContactGroup.group_id).where(
            ClientContactGroup.client_id == org_id,
            ClientContactGroup.person_id == person_id).limit(1)) is not None

    async def _contact_counts(db: AsyncSession, org_ids: list[uuid.UUID]) -> dict:
        col = getattr(PersonRole, scope_col)
        rows = (await db.execute(
            select(col, func.count())
            .where(col.in_(org_ids or [uuid.uuid4()]),
                   PersonRole.role.in_(tier_role_names),
                   PersonRole.revoked_at.is_(None))
            .group_by(col)
        )).all()
        return dict(rows)

    async def _managers(db: AsyncSession, ids: set[uuid.UUID]) -> dict:
        if not ids:
            return {}
        rows = (await db.scalars(select(Person).where(Person.id.in_(ids)))).all()
        return {p.id: ManagerRef(id=p.id, display_name=p.display_name) for p in rows}

    ItemOut = PartnerItem if is_partner else OrgItem

    async def _hierarchy(
        db: AsyncSession, orgs: list, actor: AuthContext,
    ) -> tuple[dict, dict]:
        """(visible parent names, visible child counts) for these partners in
        two set-based queries. A parent the actor can't see is simply absent
        (-> null parent_id/parent_name); child_count counts visible children,
        archived included."""
        if not is_partner or not orgs:
            return {}, {}
        cond = scope_conditions(resource, actor.access, actor.person.id)
        parent_ids = {o.parent_id for o in orgs if o.parent_id}
        names: dict = {}
        if parent_ids:
            q = select(Partner.id, Partner.name).where(Partner.id.in_(parent_ids))
            if cond is not None:
                q = q.where(cond)
            names = dict((await db.execute(q)).all())
        q = (select(Partner.parent_id, func.count())
             .where(Partner.parent_id.in_([o.id for o in orgs]))
             .group_by(Partner.parent_id))
        if cond is not None:
            q = q.where(cond)
        return names, dict((await db.execute(q)).all())

    def _item(org, counts: dict, managers: dict, actor: AuthContext,
              hierarchy: tuple[dict, dict] | None = None) -> OrgItem:
        # `notes` is staff free text ABOUT the org — internal-only, so the
        # org's own client/vendor contacts (non-global anchors) never see it
        # through list/detail (same rule as person_notes in workers.py and
        # the /notes host for these entity types).
        is_global = actor.access.is_global
        extra: dict = {}
        if is_partner:
            parent_names, child_counts = hierarchy or ({}, {})
            visible = org.parent_id in parent_names
            extra = {
                "parent_id": org.parent_id if visible else None,
                "parent_name": parent_names.get(org.parent_id),
                "child_count": child_counts.get(org.id, 0),
            }
        return ItemOut(
            id=org.id,
            name=org.name,
            code=org.code,
            partner_types=getattr(org, "partner_types", None) or [],
            status=org.status,
            tier=getattr(org, "tier", None),
            service_region=getattr(org, "service_region", None),
            phone=org.phone,
            website=org.website,
            address_line1=org.address_line1,
            address_line2=org.address_line2,
            city=org.city,
            region=org.region,
            postal_code=org.postal_code,
            country=org.country,
            notes=org.notes if is_global else None,
            account_manager=managers.get(org.account_manager),
            contact_count=counts.get(org.id, 0),
            logo_url=presign_get(org.logo_key),
            archived_at=org.archived_at,
            created_at=org.created_at,
            can_change=actor.access.can_at(resource, "change", org.id),
            **extra,
        )

    async def _item_for(db: AsyncSession, org, actor: AuthContext) -> OrgItem:
        counts = await _contact_counts(db, [org.id])
        managers = await _managers(
            db, {org.account_manager} if org.account_manager else set())
        return _item(org, counts, managers, actor,
                     await _hierarchy(db, [org], actor))

    @router.get("", response_model=list[ItemOut])
    async def list_orgs(
        db: DbSession,
        actor: AuthContext = require_permission(resource, "view"),
    ) -> list[OrgItem]:
        query = select(model).order_by(natural(model.name))
        cond = scope_conditions(resource, actor.access, actor.person.id)
        if cond is not None:
            query = query.where(cond)
        orgs = (await db.scalars(query)).all()
        counts = await _contact_counts(db, [o.id for o in orgs])
        managers = await _managers(
            db, {o.account_manager for o in orgs if o.account_manager})
        hierarchy = await _hierarchy(db, orgs, actor)
        return [_item(o, counts, managers, actor, hierarchy) for o in orgs]

    @router.get("/{org_id}", response_model=ItemOut)
    async def get_org(
        org_id: uuid.UUID,
        db: DbSession,
        actor: AuthContext = require_permission(resource, "view"),
    ) -> OrgItem:
        org = await _get_org(db, org_id, actor, "view")
        return await _item_for(db, org, actor)

    if is_partner:
        @router.get("/{org_id}/children", response_model=list[PartnerItem])
        async def list_children(
            org_id: uuid.UUID,
            db: DbSession,
            actor: AuthContext = require_permission(resource, "view"),
        ) -> list[OrgItem]:
            await _get_org(db, org_id, actor, "view")
            query = (select(Partner).where(Partner.parent_id == org_id)
                     .order_by(natural(Partner.name)))
            cond = scope_conditions(resource, actor.access, actor.person.id)
            if cond is not None:
                query = query.where(cond)
            kids = (await db.scalars(query)).all()
            counts = await _contact_counts(db, [k.id for k in kids])
            managers = await _managers(
                db, {k.account_manager for k in kids if k.account_manager})
            hierarchy = await _hierarchy(db, kids, actor)
            return [_item(k, counts, managers, actor, hierarchy) for k in kids]

    def _require_staff_for_parent(actor: AuthContext, data: dict) -> None:
        """Parent changes are staff-only (display-only hierarchy): a
        partner-scoped user may not see their parent, and must not be able to
        clear or repoint it. Checked before any lock or lookup."""
        if is_partner and "parent_id" in data and not actor.access.is_global:
            raise _err(403, "forbidden")

    def _guard_staff_fields(actor: AuthContext, org, data: dict) -> None:
        """Staff set an organization's tier, status and account manager; its
        own client or vendor logins may not. A value equal to the stored one
        is dropped from `data` instead of refused, so a form that sends every
        field still saves. (Partners have no tier: _apply answers a partner
        request that names one.)"""
        if actor.access.is_global:
            return
        stored = {"status": org.status, "account_manager_id": org.account_manager}
        if not is_partner:
            stored["tier"] = org.tier
        for field, value in stored.items():
            if field in data and data.pop(field) != value:
                raise _err(403, "staff_only_field", field=field)

    async def _set_parent(
        db: AsyncSession, org, parent_id: uuid.UUID | None, actor: AuthContext,
    ) -> None:
        """Validate and set a partner's parent. The lock is taken BEFORE the
        loop check so a rival's just-committed parent change is visible to it
        (READ COMMITTED re-reads per statement); it is held to the caller's
        commit. Clearing needs no checks."""
        if parent_id is None:
            org.parent_id = None
            return
        if parent_id == org.id:
            raise _err(422, "self_parent")
        await db.execute(select(func.pg_advisory_xact_lock(PARTNER_GRAPH_LOCK_KEY)))
        q = select(Partner.id).where(Partner.id == parent_id)
        cond = scope_conditions(resource, actor.access, actor.person.id)
        if cond is not None:
            q = q.where(cond)
        if await db.scalar(q) is None:
            raise _err(422, "parent_not_found")
        # the partner must not already sit above the proposed parent
        chain = (select(Partner.id, Partner.parent_id, literal(1).label("depth"))
                 .where(Partner.id == parent_id).cte("chain", recursive=True))
        chain = chain.union_all(
            select(Partner.id, Partner.parent_id, chain.c.depth + 1)
            .join(chain, Partner.id == chain.c.parent_id)
            .where(chain.c.depth < _PARENT_WALK_LIMIT))
        # A walk that hits the bound with ancestors still above it cannot rule
        # a loop out, so it is refused too (fail closed).
        too_deep = and_(chain.c.depth >= _PARENT_WALK_LIMIT,
                        chain.c.parent_id.is_not(None))
        if await db.scalar(select(chain.c.id).where(
                or_(chain.c.id == org.id, too_deep)).limit(1)) is not None:
            raise _err(422, "circular_parent")
        org.parent_id = parent_id

    async def _apply(db: AsyncSession, org, data: dict, actor: AuthContext):
        """Apply field updates only — the CALLER commits, so audit rows added
        after _apply always ride the same transaction as the mutation."""
        # tier is client-only, service_region is partner-only — reject the
        # wrong-kind field outright rather than silently dropping it (unlike
        # partner_types, which clients may harmlessly submit and have ignored).
        if is_partner and "tier" in data:
            raise _err(422, "tier_not_allowed")
        if not is_partner and "service_region" in data:
            raise _err(422, "service_region_not_allowed")
        if not is_partner and "parent_id" in data:
            raise _err(422, "parent_not_allowed")
        if is_partner and "parent_id" in data:
            await _set_parent(db, org, data.pop("parent_id"), actor)
        if data.get("service_region") is not None:
            data["service_region"] = data["service_region"].strip() or None
        if "account_manager_id" in data:
            manager_id = data.pop("account_manager_id")
            if manager_id is not None and await db.get(Person, manager_id) is None:
                raise _err(422, "manager_not_found")
            org.account_manager = manager_id
        if not is_partner:
            data.pop("partner_types", None)
        elif data.get("partner_types") is None:
            data.pop("partner_types", None)
        elif data["partner_types"]:
            keys = set(await db.scalars(select(StatusValue.key).where(
                StatusValue.record_type == "partner_type")))
            if unknown := [t for t in data["partner_types"] if t not in keys]:
                raise _err(422, "unknown_partner_type", values=unknown)
        for field, value in data.items():
            setattr(org, field, value)
        org.updated_at = datetime.now(UTC)

    async def _commit_or_409(db: AsyncSession) -> None:
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            raise _err(409, "name_or_code_in_use") from None

    @router.post("", response_model=ItemOut, status_code=201)
    async def create_org(
        body: OrgCreateIn,
        db: DbSession,
        actor: AuthContext = require_permission(resource, "add"),
    ) -> OrgItem:
        _require_staff_for_parent(actor, body.model_dump(exclude_unset=True))
        org = model(name=body.name, source="manual", created_by=actor.person.id)
        db.add(org)
        try:
            await db.flush()
        except IntegrityError:
            await db.rollback()
            raise _err(409, "name_or_code_in_use") from None
        data = body.model_dump(exclude_unset=True, exclude={"name"})
        data.setdefault("country", "US")
        if data["country"] is None:
            data["country"] = "US"
        _guard_staff_fields(actor, org, data)
        await _apply(db, org, data, actor)
        changes: dict = {"name": {"from": None, "to": org.name}}
        if getattr(org, "parent_id", None) is not None:
            changes["parent_id"] = {"from": None, "to": str(org.parent_id)}
        audit(db, actor_id=actor.person.id, entity_type=entity_type,
              entity_id=str(org.id), action="create",
              changes=changes)
        await _commit_or_409(db)
        return await _item_for(db, org, actor)

    @router.patch("/{org_id}", response_model=ItemOut)
    async def update_org(
        org_id: uuid.UUID,
        body: OrgUpdateIn,
        db: DbSession,
        actor: AuthContext = require_permission(resource, "change"),
    ) -> OrgItem:
        data = body.model_dump(exclude_unset=True)
        _require_staff_for_parent(actor, data)
        org = await _get_org(db, org_id, actor, "change")
        # `notes` is staff-internal (redacted to None in _item for non-global
        # actors), so a scoped client/vendor contact holding `change` on its
        # own org must not blind-overwrite it. Refuse explicitly — even an
        # explicit null — rather than silently dropping the field, so the
        # caller learns the field is off-limits (mirrors the read side).
        if "notes" in data and not actor.access.is_global:
            raise _err(403, "notes_internal")
        _guard_staff_fields(actor, org, data)
        required_fields = ("name", "status", "country") + (() if is_partner else ("tier",))
        for required in required_fields:
            if required in data and data[required] is None:
                raise _err(422, f"{required}_required")
        fields = []
        for key in data:
            if key == "account_manager_id":
                fields.append("account_manager")
            elif key == "partner_types" and not is_partner:
                continue
            # tier/service_region don't exist as attributes on the wrong
            # kind's model at all — skip them here (rather than
            # AttributeError-ing on snapshot()) and let _apply's explicit
            # checks below raise the proper 422 for the wrong-kind field.
            elif key == "tier" and is_partner:
                continue
            # (parent_id is partner-only too — same treatment)
            elif key in ("service_region", "parent_id") and not is_partner:
                continue
            else:
                fields.append(key)
        before = snapshot(org, fields)
        await _apply(db, org, data, actor)
        changes = diff(before, snapshot(org, fields))
        if changes:
            audit(db, actor_id=actor.person.id, entity_type=entity_type,
                  entity_id=str(org.id), action="update",
                  changes=changes)
        await _commit_or_409(db)
        return await _item_for(db, org, actor)

    # Archive/unarchive are a soft delete and its reversal, so they gate on
    # `delete` like assets/initiatives/containers/trucks do — client_owner /
    # vendor_owner hold `change` on their own org but must not be able to
    # retire it.
    @router.post("/{org_id}/archive", status_code=204)
    async def archive_org(
        org_id: uuid.UUID,
        db: DbSession,
        actor: AuthContext = require_permission(resource, "delete"),
    ) -> None:
        org = await _get_org(db, org_id, actor, "delete")
        org.archived_at = datetime.now(UTC)
        audit(db, actor_id=actor.person.id, entity_type=entity_type,
              entity_id=str(org_id), action="archive")
        await db.commit()

    @router.post("/{org_id}/unarchive", status_code=204)
    async def unarchive_org(
        org_id: uuid.UUID,
        db: DbSession,
        actor: AuthContext = require_permission(resource, "delete"),
    ) -> None:
        org = await _get_org(db, org_id, actor, "delete")
        org.archived_at = None
        audit(db, actor_id=actor.person.id, entity_type=entity_type,
              entity_id=str(org_id), action="restore")
        await db.commit()

    # ── contacts: scoped role grants ───────────────────────────────
    # The three writes need `change` at this organization, and compare the
    # ranks the caller and the contact have here.

    @router.get("/{org_id}/contacts", response_model=list[ContactItem])
    async def list_contacts(
        org_id: uuid.UUID,
        db: DbSession,
        actor: AuthContext = require_permission(resource, "view"),
    ) -> list[ContactItem]:
        await _get_org(db, org_id, actor, "view")
        col = getattr(PersonRole, scope_col)
        prof_col = getattr(ContactProfile, scope_col)
        rows = (await db.execute(
            select(Person, PersonRole.granted_at, PersonRole.role,
                   UserAccount.person_id, ContactProfile.org_title,
                   ContactProfile.functions)
            .join(PersonRole, PersonRole.person_id == Person.id)
            .outerjoin(UserAccount, UserAccount.person_id == Person.id)
            .outerjoin(ContactProfile,
                       (ContactProfile.person_id == Person.id) & (prof_col == org_id))
            .where(col == org_id,
                   PersonRole.role.in_(tier_role_names),
                   PersonRole.revoked_at.is_(None))
            .order_by(natural(Person.last_name), natural(Person.first_name))
        )).all()
        chips = await _chip_ids(db, org_id, [r[0].id for r in rows])
        return [
            ContactItem(
                person_id=person.id,
                display_name=person.display_name,
                email=person.email,
                phone=person.phone,
                job_title=person.job_title,
                avatar_url=presign_get(person.avatar_key),
                has_account=account_id is not None,
                granted_at=granted_at,
                tier=_tier_of(role),
                org_title=org_title,
                functions=list(functions or []),
                group_ids=chips.get(person.id, []) if actor.access.is_global else [],
                restricted=(not is_partner and (
                    _tier_of(role) == "individual" or person.id in chips)),
            )
            for person, granted_at, role, account_id, org_title, functions in rows
        ]

    @router.post("/{org_id}/contacts", status_code=201)
    async def add_contact(
        org_id: uuid.UUID,
        body: ContactAddIn,
        db: DbSession,
        actor: AuthContext = require_permission(resource, "change"),
    ) -> dict:
        """Give a person a role here: below the caller's rank here, and only
        to somebody the caller outranks here (`_check_rank`)."""
        await _get_org(db, org_id, actor, "change")
        if await db.get(Person, body.person_id) is None:
            raise _err(404, "person_not_found")
        role_name = _tier_role(body.tier)
        if body.tier == "individual" and not actor.access.is_global:
            raise _err(422, "individual_is_staff_only")
        await _check_rank(db, actor, org_id, body.person_id, role_name)

        col = getattr(PersonRole, scope_col)
        existing = await db.scalar(
            select(PersonRole.id).where(
                PersonRole.person_id == body.person_id,
                PersonRole.role.in_(tier_role_names),
                col == org_id,
                PersonRole.revoked_at.is_(None)))
        if existing is not None:
            raise _err(409, "already_a_contact")
        # a worker can't also be a client contact (409 client_worker_conflict)
        await assert_no_client_worker_mix(db, body.person_id, role_name)

        grant = PersonRole(
            person_id=body.person_id,
            role=role_name,
            granted_by=actor.person.id,
            **{scope_col: org_id},
        )
        db.add(grant)
        audit(db, actor_id=actor.person.id, entity_type=entity_type,
              entity_id=str(org_id), action="contact.add",
              changes={"person_id": {"from": None, "to": str(body.person_id)},
                       "tier": {"from": None, "to": body.tier}})
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            raise _err(409, "already_a_contact") from None
        return {"status": "granted"}

    @router.patch("/{org_id}/contacts/{person_id}")
    async def update_contact(
        org_id: uuid.UUID,
        person_id: uuid.UUID,
        body: ContactUpdateIn,
        db: DbSession,
        actor: AuthContext = require_permission(resource, "change"),
    ) -> dict:
        """Change a contact's tier, title, functions or groups here, under
        the rank rule of `_check_rank`."""
        await _get_org(db, org_id, actor, "change")
        col = getattr(PersonRole, scope_col)
        current = (await db.scalars(
            select(PersonRole).where(
                PersonRole.person_id == person_id,
                PersonRole.role.in_(tier_role_names),
                col == org_id,
                PersonRole.revoked_at.is_(None))
        )).one_or_none()
        if current is None:
            raise _err(404, "contact_not_found")

        data = body.model_dump(exclude_unset=True)
        if "functions" in data:
            # explicit null clears the tag list (the column is NOT NULL,
            # so None can't pass through to the model)
            data["functions"] = (
                _normalize_functions(data["functions"])
                if data["functions"] is not None else [])
        if data.get("org_title") is not None:
            data["org_title"] = data["org_title"].strip() or None

        new_tier = data.get("tier")
        new_role_name = _tier_role(new_tier) if new_tier is not None else None
        group_ids = data.pop("group_ids", None) if "group_ids" in data else None
        if "group_ids" in body.model_fields_set:
            if is_partner:
                raise _err(422, "groups_not_for_partners")
            if not actor.access.is_global:
                raise _err(403, "forbidden")
            group_ids = list(dict.fromkeys(body.group_ids or []))
        if not actor.access.is_global and new_tier is not None:
            if new_tier == "individual":
                raise _err(422, "individual_is_staff_only")
            if await _is_restricted(db, org_id, person_id, current.role):
                raise _err(403, "restricted_contact")
        # rank rules apply whenever a tier is requested (even a no-op one,
        # to match prior behavior); metadata-only edits skip the new-role
        # check but still enforce the target-person rank rule
        await _check_rank(db, actor, org_id, person_id, new_role_name)

        old_tier = _tier_of(current.role)
        result_tier = old_tier
        if new_tier is not None and new_tier != old_tier:
            # a new tier is a new grant: refused beside a worker role, even
            # one held from before the rule (which stays as it is)
            await assert_no_client_worker_mix(db, person_id, new_role_name)
            now = datetime.now(UTC)
            current.revoked_at = now
            current.revoked_by = actor.person.id
            current.updated_at = now
            db.add(PersonRole(
                person_id=person_id,
                role=new_role_name,
                granted_by=actor.person.id,
                **{scope_col: org_id},
            ))
            audit(db, actor_id=actor.person.id, entity_type=entity_type,
                  entity_id=str(org_id), action="contact.tier",
                  changes={"person_id": {"from": None, "to": str(person_id)},
                           "tier": {"from": old_tier, "to": new_tier}})
            result_tier = new_tier

        if group_ids is not None:
            # chips limit what a viewer sees, but the kiosk applies no group
            # rule: refused beside a worker role, even a legacy one
            if group_ids and await holds_worker(db, person_id):
                raise RoleMixError()
            # the client's group lock: a group can't be deleted between the
            # check below and this commit (clientgroups.service.delete_group)
            await lock_clients(db, [org_id])
            found = set((await db.scalars(select(ClientGroup.id).where(
                ClientGroup.client_id == org_id,
                ClientGroup.id.in_(group_ids)))).all())
            if found != set(group_ids):
                raise _err(422, "group_not_in_client")
            before_ids = set((await db.scalars(select(ClientContactGroup.group_id)
                .where(ClientContactGroup.client_id == org_id,
                       ClientContactGroup.person_id == person_id))).all())
            if before_ids != found:
                await db.execute(delete(ClientContactGroup).where(
                    ClientContactGroup.client_id == org_id,
                    ClientContactGroup.person_id == person_id))
                for gid in group_ids:
                    db.add(ClientContactGroup(
                        person_id=person_id, client_id=org_id, group_id=gid))
                audit(db, actor_id=actor.person.id, entity_type=entity_type,
                      entity_id=str(org_id), action="contact.groups",
                      changes={"person_id": {"from": None, "to": str(person_id)},
                               "group_ids": {
                                   "from": sorted(str(g) for g in before_ids),
                                   "to": sorted(str(g) for g in found)}})

        prof_col = getattr(ContactProfile, scope_col)
        prof = (await db.scalars(select(ContactProfile).where(
            ContactProfile.person_id == person_id, prof_col == org_id))).one_or_none()

        meta_fields = {k: data[k] for k in ("org_title", "functions") if k in data}
        if meta_fields:
            before = {"org_title": prof.org_title if prof else None,
                     "functions": list(prof.functions) if prof else []}
            if prof is None:
                prof = ContactProfile(
                    person_id=person_id, functions=[], **{scope_col: org_id})
                db.add(prof)
            for field, value in meta_fields.items():
                setattr(prof, field, value)
            prof.updated_by = actor.person.id
            prof.updated_at = datetime.now(UTC)
            after = {"org_title": prof.org_title, "functions": list(prof.functions)}
            pdiff = diff(before, after)
            if pdiff:
                audit(db, actor_id=actor.person.id, entity_type=entity_type,
                      entity_id=str(org_id), action="contact.update",
                      changes={"person_id": {"from": None, "to": str(person_id)},
                               **pdiff})

        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            raise _err(409, "already_a_contact") from None
        return {
            "status": "updated",
            "tier": result_tier,
            "org_title": prof.org_title if prof else None,
            "functions": list(prof.functions) if prof else [],
        }

    @router.delete("/{org_id}/contacts/{person_id}", status_code=204)
    async def remove_contact(
        org_id: uuid.UUID,
        person_id: uuid.UUID,
        db: DbSession,
        actor: AuthContext = require_permission(resource, "change"),
    ) -> None:
        """End a contact's role here. The rank rule is the one for editing a
        contact (their role at another organization doesn't protect them),
        with one exception: it is not applied when someone who may change the
        organization removes themselves."""
        await _get_org(db, org_id, actor, "change")
        col = getattr(PersonRole, scope_col)
        cur_role = await db.scalar(select(PersonRole.role).where(
            PersonRole.person_id == person_id,
            PersonRole.role.in_(tier_role_names),
            col == org_id, PersonRole.revoked_at.is_(None)))
        if cur_role is None:
            raise _err(404, "contact_not_found")
        if not actor.access.is_global and await _is_restricted(
                db, org_id, person_id, cur_role):
            raise _err(403, "restricted_contact")
        if person_id != actor.person.id:
            await _check_rank(db, actor, org_id, person_id)
        result = await db.execute(
            update(PersonRole)
            .where(PersonRole.person_id == person_id,
                   PersonRole.role.in_(tier_role_names),
                   col == org_id,
                   PersonRole.revoked_at.is_(None))
            .values(revoked_at=datetime.now(UTC), revoked_by=actor.person.id)
        )
        if result.rowcount == 0:
            raise _err(404, "contact_not_found")
        if not is_partner:
            await db.execute(delete(ClientContactGroup).where(
                ClientContactGroup.client_id == org_id,
                ClientContactGroup.person_id == person_id))
        prof_col = getattr(ContactProfile, scope_col)
        await db.execute(delete(ContactProfile).where(
            ContactProfile.person_id == person_id, prof_col == org_id))
        audit(db, actor_id=actor.person.id, entity_type=entity_type,
              entity_id=str(org_id), action="contact.remove",
              changes={"person_id": {"from": None, "to": str(person_id)}})
        await db.commit()

    return router


clients_router = _make_org_router(
    prefix="/clients", model=Client, contact_role="client_viewer",
    scope_col="client_id", resource="clients")
partners_router = _make_org_router(
    prefix="/partners", model=Partner, contact_role="vendor_viewer",
    scope_col="partner_id", resource="partners")


# ── client activity feed (rollup via processed_scans.asset_id) ─────
# _get_org lives inside the factory closure above and isn't reachable from
# here — duplicate its org-lookup + scope-404 shape instead, same as
# list_partner_workers does below for the partners side.

async def _client_in_scope(db: AsyncSession, org_id: uuid.UUID,
                           actor: AuthContext) -> None:
    if await db.get(Client, org_id) is None:
        raise _err(404, "org_not_found")
    cond = scope_conditions("clients", actor.access, actor.person.id)
    if cond is not None:
        visible = await db.scalar(
            select(Client.id).where(Client.id == org_id, cond))
        if visible is None:
            raise _err(404, "org_not_found")


@clients_router.get("/{org_id}/activity", response_model=ClientActivityOut)
async def client_activity(
    org_id: uuid.UUID, db: DbSession,
    actor: AuthContext = require_permission("clients", "view"),
    limit: int = Query(30, ge=1, le=100),
) -> ClientActivityOut:
    """Recent processed scans on the client's assets — the dashboard's
    read-only activity feed. activity_7d spans the trailing 7 days
    regardless of limit. Lives under `clients` so client anchors need no
    scans grant. Only assets the actor can see count (the asset scope,
    client groups included)."""
    await _client_in_scope(db, org_id, actor)

    asset_ids = select(Asset.id).where(Asset.client_id == org_id,
                                       Asset.archived_at.is_(None))
    asset_cond = scope_conditions("assets", actor.access, actor.person.id)
    if asset_cond is not None:
        asset_ids = asset_ids.where(asset_cond)
    base = (ProcessedScan.asset_id.in_(asset_ids)
            & ProcessedScan.archived_at.is_(None))
    week_ago = datetime.now(UTC) - timedelta(days=7)
    activity_7d = (await db.execute(select(func.count()).where(
        base, ProcessedScan.scanned_at >= week_ago))).scalar_one()
    rows = (await db.execute(select(ProcessedScan).where(base)
        .order_by(ProcessedScan.scanned_at.desc()).limit(limit))
        ).scalars().all()

    assets = {r.id: r for r in (await db.execute(select(Asset).where(
        Asset.id.in_({s.asset_id for s in rows})))).scalars()} if rows else {}
    site_ids = {s.site_id for s in rows if s.site_id}
    sites = {r.id: r.name for r in (await db.execute(select(Site).where(
        Site.id.in_(site_ids)))).scalars()} if site_ids else {}
    vocab = {v.key: v for v in (await db.execute(select(StatusValue).where(
        StatusValue.record_type == "asset"))).scalars()}

    events = []
    for s in rows:
        a = assets.get(s.asset_id)
        sv = vocab.get(s.status) if s.status is not None else None
        events.append(ClientActivityItem(
            id=s.id, scanned_at=s.scanned_at, asset_id=s.asset_id,
            asset_name=a.name if a else None,
            serial_number=a.serial_number if a else None,
            status=s.status,
            status_label=sv.label if sv else s.status,
            status_color=sv.color if sv else "#51606f",
            site_name=sites.get(s.site_id), device_id=s.device_id))
    return ClientActivityOut(events=events, activity_7d=activity_7d)


@clients_router.get("/{org_id}/asset-totals", response_model=AssetTotalsOut)
async def client_asset_totals(
    org_id: uuid.UUID, db: DbSession,
    actor: AuthContext = require_permission("clients", "view"),
) -> AssetTotalsOut:
    """True counts of the client's live assets, never narrowed by client
    groups (the dashboard's "Total assets" and "In transit")."""
    await _client_in_scope(db, org_id, actor)
    counts = dict((await db.execute(
        select(Asset.status, func.count())
        .where(Asset.client_id == org_id, Asset.archived_at.is_(None))
        .group_by(Asset.status))).all())
    return AssetTotalsOut(total=sum(counts.values()), by_status=counts)


# ── partner-supplied workers (rollup via worker_profiles.partner_id) ─

@partners_router.get("/{partner_id}/workers", response_model=list[WorkerItem])
async def list_partner_workers(
    partner_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("partners", "view"),
) -> list[WorkerItem]:
    from datetime import date

    from sqlalchemy import func

    from serversherpa.api.schemas import PartnerRef
    from serversherpa.db.models import WorkerCertification

    if await db.get(Partner, partner_id) is None:
        raise _err(404, "org_not_found")
    cond = scope_conditions("partners", actor.access, actor.person.id)
    if cond is not None:
        visible = await db.scalar(
            select(Partner.id).where(Partner.id == partner_id, cond))
        if visible is None:
            raise _err(404, "org_not_found")

    today = date.today()
    rows = (await db.execute(
        select(Person, WorkerProfile, UserAccount.person_id)
        .join(WorkerProfile, WorkerProfile.person_id == Person.id)
        .join(PersonRole, (PersonRole.person_id == Person.id)
              & (PersonRole.role == "worker")
              & (PersonRole.revoked_at.is_(None)))
        .outerjoin(UserAccount, UserAccount.person_id == Person.id)
        .where(WorkerProfile.partner_id == partner_id,
               Person.archived_at.is_(None))
        .order_by(natural(Person.last_name), natural(Person.first_name))
    )).all()

    person_ids = [p.id for p, *_ in rows]
    cert_rows = (await db.execute(
        select(WorkerCertification.person_id, func.count(),
               func.count().filter(WorkerCertification.expires_on < today))
        .where(WorkerCertification.person_id.in_(person_ids or [uuid.uuid4()]))
        .group_by(WorkerCertification.person_id)
    )).all()
    certs = {pid: (t, e) for pid, t, e in cert_rows}
    labels = await status_labels(db, "worker")
    lvl_colors = await level_colors(db)

    return [
        WorkerItem(
            person_id=person.id,
            display_name=person.display_name,
            first_name=person.first_name,
            last_name=person.last_name,
            contact_email=person.email,
            phone=person.phone,
            avatar_url=presign_get(person.avatar_key),
            has_account=account_id is not None,
            trade=profile.trade,
            **level_fields(profile.level, lvl_colors),
            **status_fields(profile.status, labels),
            status_note=profile.status_note,
            will_travel=profile.will_travel,
            travel_region=profile.travel_region,
            travel_restrictions=profile.travel_restrictions,
            partner=PartnerRef(id=partner_id, name=""),  # implicit on this page
            cert_count=certs.get(person.id, (0, 0))[0],
            certs_expired=certs.get(person.id, (0, 0))[1],
        )
        for person, profile, account_id in rows
    ]

# ── people picker (all people, accounted or not) ───────────────────

people_router = APIRouter(prefix="/people", tags=["people"])


@people_router.get("", response_model=list[PersonListItem])
async def list_people(
    db: DbSession,
    actor: AuthContext = require_permission("users", "view"),
) -> list[PersonListItem]:
    query = (
        select(Person, UserAccount.person_id)
        .outerjoin(UserAccount, UserAccount.person_id == Person.id)
        .where(Person.archived_at.is_(None),
               Person.source != KIOSK_MOVE_SOURCE)   # a move's hidden kiosk identity
        .order_by(natural(Person.last_name), natural(Person.first_name))
    )
    cond = scope_conditions("users", actor.access, actor.person.id)
    if cond is not None:
        query = query.where(cond)
    rows = (await db.execute(query)).all()
    return [
        PersonListItem(
            person_id=person.id,
            display_name=person.display_name,
            email=person.email,
            job_title=person.job_title,
            avatar_url=presign_get(person.avatar_key),
            has_account=account_id is not None,
        )
        for person, account_id in rows
    ]


# ── external directory (client/partner contacts + external role) ───

external_router = APIRouter(prefix="/external", tags=["external"])

# role name -> (org kind, tier) — mirrors the {prefix}_{tier} naming the
# _make_org_router factory uses for its own tier_roles mapping
_ORG_TIER_ROLES: dict[str, tuple[str, str]] = {
    "client_owner": ("client", "owner"),
    "client_admin": ("client", "admin"),
    "client_viewer": ("client", "viewer"),
    "client_individual": ("client", "individual"),
    "vendor_owner": ("partner", "owner"),
    "vendor_admin": ("partner", "admin"),
    "vendor_viewer": ("partner", "viewer"),
}


@external_router.get("", response_model=ExternalDirectoryOut)
async def list_external(
    db: DbSession,
    actor: AuthContext = require_permission("users", "view"),
) -> ExternalDirectoryOut:
    grant_rows = (await db.execute(
        select(PersonRole.person_id, PersonRole.role,
               PersonRole.client_id, PersonRole.partner_id)
        .where(PersonRole.role.in_([*_ORG_TIER_ROLES, "external"]),
               PersonRole.revoked_at.is_(None))
    )).all()

    person_ids = {pid for pid, *_ in grant_rows}
    if not actor.access.is_global:
        # non-global actors — use the actor's own access info directly
        # rather than a SQL scope condition (this query aggregates across
        # several tables, so there's no single column to filter on)
        person_ids &= {actor.person.id}

    # function_tags aggregates across ALL contact_profiles rows regardless
    # of which people this actor can see — that's fine for a global actor
    # (it's their own tenant's suggestion list) but would leak other
    # people's org metadata to a self-scoped caller, who has no editing
    # surface that needs suggestions anyway.
    function_tags = sorted({
        tag for functions in (await db.scalars(select(ContactProfile.functions))).all()
        for tag in (functions or [])
    }) if actor.access.is_global else []

    if not person_ids:
        return ExternalDirectoryOut(people=[], function_tags=function_tags)

    client_ids = {cid for _, _, cid, _ in grant_rows if cid}
    partner_ids = {pid for _, _, _, pid in grant_rows if pid}
    client_names = {c.id: c.name for c in (await db.scalars(
        select(Client).where(Client.id.in_(client_ids or [uuid.uuid4()])))).all()}
    partner_names = {p.id: p.name for p in (await db.scalars(
        select(Partner).where(Partner.id.in_(partner_ids or [uuid.uuid4()])))).all()}

    profiles = (await db.scalars(
        select(ContactProfile).where(ContactProfile.person_id.in_(person_ids)))).all()
    profile_by_key = {(p.person_id, p.client_id, p.partner_id): p for p in profiles}

    links_by_person: dict[uuid.UUID, list[ExternalLinkItem]] = {}
    for pid, role, cid, ptid in grant_rows:
        if pid not in person_ids or role not in _ORG_TIER_ROLES:
            continue
        kind, tier = _ORG_TIER_ROLES[role]
        org_id = cid if kind == "client" else ptid
        org_name = (client_names if kind == "client" else partner_names).get(org_id, "")
        prof = profile_by_key.get((pid, cid, ptid))
        links_by_person.setdefault(pid, []).append(ExternalLinkItem(
            kind=kind, org_id=org_id, org_name=org_name, tier=tier,
            org_title=prof.org_title if prof else None,
            functions=list(prof.functions) if prof else [],
        ))

    people_rows = (await db.execute(
        select(Person, UserAccount)
        .outerjoin(UserAccount, UserAccount.person_id == Person.id)
        .where(Person.id.in_(person_ids), Person.archived_at.is_(None))
        .order_by(natural(Person.last_name), natural(Person.first_name))
    )).all()

    people_out = []
    for person, account in people_rows:
        if account is None:
            login_status = "none"
        elif account.disabled_at is not None:
            login_status = "disabled"
        elif account.password_hash is None:
            login_status = "invited"
        else:
            login_status = "active"
        people_out.append(ExternalPersonItem(
            person_id=person.id,
            display_name=person.display_name,
            first_name=person.first_name,
            last_name=person.last_name,
            email=person.email,
            phone=person.phone,
            avatar_url=presign_get(person.avatar_key),
            has_login=account is not None,
            login_status=login_status,
            links=links_by_person.get(person.id, []),
        ))

    return ExternalDirectoryOut(people=people_out, function_tags=function_tags)
