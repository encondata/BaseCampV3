"""Access control admin API. Reads need access:view (floored on for every
global-anchor role — anti-lockout); writes need access:change + rank rules."""

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select

from serversherpa.access.apply import apply_overrides
from serversherpa.access.copy import MODES, PARTS, apply_copy, plan_copy
from serversherpa.access.defaults import GATE_BYPASS_RANK
from serversherpa.access.effective import effective_cells
from serversherpa.access.resolver import AccessInfo, can_touch_rank
from serversherpa.access.resources import (
    ACTIONS, hidden_resources, hidden_roles, shown_resources, shown_role_names,
)
from serversherpa.api.deps import AuthContext, DbSession, require_permission
from serversherpa.db.models import (
    AccessGroup, AccessGroupMember, PermissionOverride, Person, PersonRole,
    ResourceGroupGate, Role, RolePermission,
)
from serversherpa.db.ordering import natural
from serversherpa.services.audit import audit
from serversherpa.services.move_password import KIOSK_MOVE_SOURCE
from serversherpa.services.storage import presign_get
from serversherpa.services.totp import SECURITY_SECTION
from serversherpa.system.config_store import read_section

router = APIRouter(prefix="/access", tags=["access"])


def _err(status: int, code: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code})


async def _role_matrices(db: DbSession) -> dict[str, dict[str, dict[str, bool]]]:
    out: dict[str, dict[str, dict[str, bool]]] = {}
    for role, res, action in (await db.execute(
        select(RolePermission.role, RolePermission.resource,
               RolePermission.action))).all():
        out.setdefault(role, {}).setdefault(res, {})[action] = True
    return out


@router.get("/summary")
async def summary(
    db: DbSession,
    _actor: AuthContext = require_permission("access", "view"),
) -> dict:
    # Learning off: no `learning` resource, row, gate or count, and no
    # learning_admin role; what is stored for them stays as it is
    shown = shown_resources()
    roles = (await db.scalars(select(Role)
                              .where(Role.name.not_in(hidden_roles()))
                              .order_by(Role.rank.desc(), natural(Role.name)))).all()
    matrices = await _role_matrices(db)
    member_counts = dict((await db.execute(
        select(PersonRole.role, func.count(func.distinct(PersonRole.person_id)))
        .where(PersonRole.revoked_at.is_(None)).group_by(PersonRole.role))).all())

    groups = (await db.scalars(select(AccessGroup).order_by(natural(AccessGroup.name)))).all()
    members_by_group: dict = {}
    rows = (await db.execute(
        select(AccessGroupMember.group_id, Person)
        .join(Person, Person.id == AccessGroupMember.person_id))).all()
    for gid, person in rows:
        members_by_group.setdefault(gid, []).append({
            "person_id": str(person.id), "display_name": person.display_name,
            "avatar_url": presign_get(person.avatar_key)})
    gates: dict[str, list[str]] = {}
    for res, gid in (await db.execute(
        select(ResourceGroupGate.resource, ResourceGroupGate.group_id))).all():
        if res in shown:
            gates.setdefault(res, []).append(str(gid))

    n_members = (await db.execute(
        select(func.count(func.distinct(PersonRole.person_id)))
        .where(PersonRole.revoked_at.is_(None),
               PersonRole.role.not_in(hidden_roles())))).scalar_one()
    n_overrides = (await db.execute(
        select(func.count()).select_from(PermissionOverride)
        .where(PermissionOverride.resource.not_in(hidden_resources())))).scalar_one()
    security = await read_section(db, SECURITY_SECTION)

    def matrix_for(name: str) -> dict:
        m = matrices.get(name, {})
        return {res: {a: m.get(res, {}).get(a, False) for a in ACTIONS}
                for res in shown}

    return {
        # the site's two-factor master switch: role/group "Require 2FA"
        # switches have no effect while it's off
        "two_factor_enabled": bool(security.get("two_factor_enabled")),
        "stats": {"members": n_members, "roles": len(roles),
                  "groups": len(groups), "gated_resources": len(gates),
                  "overrides": n_overrides},
        "resources": [
            {"id": r.id, "label": r.label, "developer_only": r.developer_only,
             "always_viewable": r.always_viewable,
             "gated_by": gates.get(r.id, [])}
            for r in shown.values()],
        "roles": [
            {"name": r.name, "label": r.label or r.name, "color": r.color,
             "description": r.description, "rank": r.rank,
             "scope_anchor": r.scope_anchor, "is_system": r.is_system,
             "member_count": member_counts.get(r.name, 0),
             "totp_required": r.totp_required,
             "matrix": matrix_for(r.name)}
            for r in roles],
        "groups": [
            {"id": str(g.id), "name": g.name, "description": g.description,
             "icon": g.icon,
             "member_count": len(members_by_group.get(g.id, [])),
             "totp_required": g.totp_required,
             "members": members_by_group.get(g.id, [])}
            for g in groups],
    }


@router.get("/effective/{person_id}")
async def effective(
    person_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("access", "view"),
) -> dict:
    if actor.access.max_rank < GATE_BYPASS_RANK and person_id != actor.person.id:
        raise _err(403, "not_your_record")
    person = await db.get(Person, person_id)
    if person is None:
        raise _err(404, "person_not_found")

    eff = await effective_cells(db, person_id)
    return {
        "person_id": str(person_id), "display_name": person.display_name,
        "roles": shown_role_names(eff.access.role_names), "max_rank": eff.access.max_rank,
        "groups": [{"id": str(gid), "name": name} for gid, name in eff.groups],
        "scope": eff.scope,
        "cells": eff.cells,
    }


class MatrixIn(BaseModel):
    matrix: dict[str, dict[str, bool]]


class RoleCloneIn(BaseModel):
    source: str
    name: str
    label: str
    rank: int


async def _load_role_for_edit(
    db: DbSession, actor: AuthContext, name: str,
) -> Role:
    role = await db.get(Role, name)
    if role is None or name in hidden_roles():
        raise _err(404, "role_not_found")
    if not can_touch_rank(actor.access.max_rank, role.rank):
        raise _err(403, "rank_too_low")
    return role


async def _validated_matrix_edit(
    db: DbSession, actor: AuthContext, name: str, body: MatrixIn,
) -> tuple[Role, set[tuple[str, str]], set[tuple[str, str]]]:
    """Guards shared by the matrix PUT and its preview: role editable at the
    actor's rank, not a role the actor holds, known cells, developer-only
    and access:view locks. Returns (role, before, desired).

    A hidden resource (Learning while it's off) is refused like an unknown
    one, and `before` leaves its stored grants out, so a save neither
    revokes nor audits them: they stay as they are."""
    role = await _load_role_for_edit(db, actor, name)
    if role.name in actor.roles:
        # rank alone doesn't catch this: an actor can outrank a role they
        # also hold (e.g. an admin who was also granted staff), and editing
        # its matrix would self-servingly widen their own effective grants.
        # Scoped to matrix edits only — deleting a role you hold is a
        # different (and already-guarded) operation, see delete_role.
        raise _err(403, "cannot_edit_own_role")
    shown = shown_resources()
    for res, actions in body.matrix.items():
        if res not in shown:
            raise _err(422, "unknown_resource")
        for a, on in actions.items():
            if a not in ACTIONS:
                raise _err(422, "unknown_action")
            if on and shown[res].developer_only and name != "developer":
                raise _err(422, "developer_only_resource")
    if not body.matrix.get("access", {}).get("view", False):
        raise _err(422, "access_view_locked")
    before = {(rp.resource, rp.action) for rp in await db.scalars(
        select(RolePermission).where(RolePermission.role == name,
                                     RolePermission.resource.not_in(hidden_resources())))}
    desired = {(res, a) for res, actions in body.matrix.items()
               for a, on in actions.items() if on}
    return role, before, desired


@router.put("/roles/{name}/matrix")
async def put_matrix(
    name: str,
    body: MatrixIn,
    db: DbSession,
    actor: AuthContext = require_permission("access", "change"),
) -> dict:
    role, before, desired = await _validated_matrix_edit(db, actor, name, body)
    for res, a in before - desired:
        await db.execute(
            RolePermission.__table__.delete().where(
                RolePermission.role == name,
                RolePermission.resource == res,
                RolePermission.action == a))
    for res, a in desired - before:
        db.add(RolePermission(role=name, resource=res, action=a))
    audit(db, actor_id=actor.person.id, entity_type="role", entity_id=name,
          action="matrix.update",
          changes={"granted": sorted(f"{r}:{a}" for r, a in desired - before),
                   "revoked": sorted(f"{r}:{a}" for r, a in before - desired)})
    await db.commit()
    return {"role": name, "grants": len(desired)}


async def _access_signatures(
    db: DbSession, person_ids: list[uuid.UUID],
) -> dict[uuid.UUID, tuple]:
    """Everything `effective_cells` reads per person — active role grants
    (with their client/partner anchor), access groups and overrides — as one
    hashable value per person. Two people with the same signature resolve to
    the same effective access, so the preview can resolve them once."""
    sigs: dict[uuid.UUID, tuple] = {}
    if not person_ids:
        return sigs
    roles: dict[uuid.UUID, set] = {}
    groups: dict[uuid.UUID, set] = {}
    overrides: dict[uuid.UUID, set] = {}
    for pid, role, client_id, partner_id in (await db.execute(
        select(PersonRole.person_id, PersonRole.role, PersonRole.client_id,
               PersonRole.partner_id)
        .where(PersonRole.person_id.in_(person_ids),
               PersonRole.revoked_at.is_(None)))).all():
        roles.setdefault(pid, set()).add((role, client_id, partner_id))
    for pid, gid in (await db.execute(
        select(AccessGroupMember.person_id, AccessGroupMember.group_id)
        .where(AccessGroupMember.person_id.in_(person_ids)))).all():
        groups.setdefault(pid, set()).add(gid)
    for pid, res, action, allow in (await db.execute(
        select(PermissionOverride.person_id, PermissionOverride.resource,
               PermissionOverride.action, PermissionOverride.allow)
        .where(PermissionOverride.person_id.in_(person_ids)))).all():
        overrides.setdefault(pid, set()).add((res, action, allow))
    for pid in person_ids:
        sigs[pid] = (frozenset(roles.get(pid, ())),
                     frozenset(groups.get(pid, ())),
                     frozenset(overrides.get(pid, ())))
    return sigs


def _cell_changes(current: AccessInfo, draft: AccessInfo, resource: str,
                  action: str) -> bool:
    """Whether a draft changes what one person may do: anywhere, or, for
    anyone but a global actor, at one of their clients or partners or on
    their own row. Each role counts only at its own organization (SS-675),
    so a cell another role still allows somewhere can change at one of them.
    A global actor's roles count everywhere, so `can` is all there is."""
    if current.can(resource, action) != draft.can(resource, action):
        return True
    if current.is_global:
        return False
    return (current.clients_with(resource, action) != draft.clients_with(resource, action)
            or current.partners_with(resource, action) != draft.partners_with(resource, action)
            or current.self_can(resource, action) != draft.self_can(resource, action))


@router.post("/roles/{name}/matrix/preview")
async def preview_matrix(
    name: str,
    body: MatrixIn,
    db: DbSession,
    actor: AuthContext = require_permission("access", "change"),
) -> dict:
    """Who a matrix change would affect: every member's effective cells are
    re-resolved with this role's grants swapped for the draft. Writes nothing.
    A cell that changes at any of a member's organizations is one flip
    (`_cell_changes`); one that changes at none is masked.

    Members of one role overwhelmingly share the same access, so the two
    resolves run once per distinct access signature (roles + groups +
    overrides), not once per member."""
    _, before, desired = await _validated_matrix_edit(db, actor, name, body)
    # A stale role_permissions row can name a resource or action the registry
    # no longer knows; such a cell has no effective value to compare, so it is
    # left out of the diff entirely rather than raising a KeyError below.
    known = {(res, a) for res in shown_resources() for a in ACTIONS}
    granted_cells = (desired - before) & known
    revoked_cells = (before - desired) & known
    changed = granted_cells | revoked_cells
    members = (await db.execute(
        select(Person)
        # IN (subquery), not JOIN + DISTINCT: SELECT DISTINCT needs every
        # ORDER BY expression in the select list, and the natural collation
        # wraps them.
        .where(Person.id.in_(
            select(PersonRole.person_id)
            .where(PersonRole.role == name, PersonRole.revoked_at.is_(None))))
        .where(Person.source != KIOSK_MOVE_SOURCE)   # a move's hidden kiosk identity
        .order_by(natural(Person.last_name), natural(Person.first_name)))).scalars().all()
    signatures = await _access_signatures(db, [p.id for p in members])
    cache: dict[tuple, tuple] = {}
    out = []
    affected = 0
    for person in members:
        sig = signatures[person.id]
        if sig not in cache:
            cache[sig] = (
                await effective_cells(db, person.id),
                await effective_cells(db, person.id,
                                      role_grants_override={name: desired}))
        current, draft = cache[sig]
        flips, masked = [], []
        for res, action in sorted(changed):
            if action not in current.cells.get(res, {}):
                continue
            if _cell_changes(current.access, draft.access, res, action):
                # a cell only ever follows its grant, so it changes the same
                # way at every organization where it does
                now = (res, action) in granted_cells
                flips.append({"resource": res, "action": action,
                              "from": not now, "to": now})
            else:
                masked.append({"resource": res, "action": action,
                               "by": draft.cells[res][action]["source"]})
        if flips:
            affected += 1
        out.append({"person_id": str(person.id), "display_name": person.display_name,
                    "avatar_url": presign_get(person.avatar_key),
                    "max_rank": current.access.max_rank,
                    "flips": flips, "masked": masked})
    # Most-affected first. Python's sort is stable, so within one flip count
    # members keep the natural last-name order the query above returned.
    out.sort(key=lambda m: -len(m["flips"]))
    return {"role": name,
            "granted": sorted(f"{r}:{a}" for r, a in granted_cells),
            "revoked": sorted(f"{r}:{a}" for r, a in revoked_cells),
            "member_count": len(members), "affected_count": affected,
            "members": out}


@router.post("/roles", status_code=201)
async def clone_role(
    body: RoleCloneIn,
    db: DbSession,
    actor: AuthContext = require_permission("access", "change"),
) -> dict:
    source = await db.get(Role, body.source)
    if source is None or body.source in hidden_roles():
        raise _err(404, "role_not_found")
    if not can_touch_rank(actor.access.max_rank, body.rank):
        raise _err(403, "rank_too_low")
    if await db.get(Role, body.name) is not None:
        raise _err(409, "role_exists")
    db.add(Role(name=body.name, description=f"Custom role cloned from {body.source}",
                rank=body.rank, scope_anchor=source.scope_anchor,
                is_system=False, label=body.label, color=source.color))
    await db.flush()
    for rp in await db.scalars(
            select(RolePermission).where(RolePermission.role == body.source)):
        db.add(RolePermission(role=body.name, resource=rp.resource,
                              action=rp.action))
    audit(db, actor_id=actor.person.id, entity_type="role", entity_id=body.name,
          action="role.clone", changes={"source": {"from": None, "to": body.source},
                                        "rank": {"from": None, "to": body.rank}})
    await db.commit()
    return {"name": body.name, "rank": body.rank,
            "scope_anchor": source.scope_anchor}


@router.delete("/roles/{name}", status_code=204)
async def delete_role(
    name: str,
    db: DbSession,
    actor: AuthContext = require_permission("access", "change"),
) -> None:
    role = await _load_role_for_edit(db, actor, name)
    if role.is_system:
        raise _err(422, "system_role")
    # ANY grant row blocks deletion, revoked or not: person_roles keeps
    # revoked grants for history and its FK to roles has no ondelete, so
    # deleting a role with historical grants would raise IntegrityError.
    in_use = await db.scalar(select(PersonRole.id).where(
        PersonRole.role == name).limit(1))
    if in_use:
        raise _err(409, "role_in_use")
    audit(db, actor_id=actor.person.id, entity_type="role", entity_id=name,
          action="role.delete")
    await db.delete(role)
    await db.commit()


class GroupIn(BaseModel):
    name: str
    description: str = ""
    icon: str = "users"


class MembersIn(BaseModel):
    person_ids: list[uuid.UUID]


class GatesIn(BaseModel):
    group_ids: list[uuid.UUID]


NOT_GATEABLE = {"access", "devtools"}


async def _target_max_rank(db: DbSession, person_id: uuid.UUID) -> int:
    rank = await db.scalar(
        select(func.max(Role.rank))
        .join(PersonRole, PersonRole.role == Role.name)
        .where(PersonRole.person_id == person_id,
               PersonRole.revoked_at.is_(None)))
    return rank or 0


@router.post("/groups", status_code=201)
async def create_group(
    body: GroupIn,
    db: DbSession,
    actor: AuthContext = require_permission("access", "change"),
) -> dict:
    exists = await db.scalar(select(AccessGroup.id).where(
        AccessGroup.name == body.name))
    if exists:
        raise _err(409, "group_exists")
    group = AccessGroup(name=body.name, description=body.description,
                        icon=body.icon, created_by=actor.person.id)
    db.add(group)
    await db.flush()
    audit(db, actor_id=actor.person.id, entity_type="access_group",
          entity_id=str(group.id), action="group.create",
          changes={"name": {"from": None, "to": body.name}})
    await db.commit()
    return {"id": str(group.id), "name": group.name}


@router.delete("/groups/{group_id}", status_code=204)
async def delete_group(
    group_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("access", "change"),
) -> None:
    group = await db.get(AccessGroup, group_id)
    if group is None:
        raise _err(404, "group_not_found")
    audit(db, actor_id=actor.person.id, entity_type="access_group",
          entity_id=str(group_id), action="group.delete",
          changes={"name": {"from": group.name, "to": None}})
    await db.delete(group)   # members + gates cascade
    await db.commit()


class TotpFlagIn(BaseModel):
    totp_required: bool


@router.patch("/groups/{group_id}")
async def patch_group(
    group_id: uuid.UUID,
    body: TotpFlagIn,
    db: DbSession,
    actor: AuthContext = require_permission("access", "change"),
) -> dict:
    group = await db.get(AccessGroup, group_id)
    if group is None:
        raise _err(404, "group_not_found")
    if group.totp_required != body.totp_required:
        audit(db, actor_id=actor.person.id, entity_type="access_group",
              entity_id=str(group_id), action="group.update",
              changes={"totp_required": {"from": group.totp_required, "to": body.totp_required}})
        group.totp_required = body.totp_required
        group.updated_at = datetime.now(UTC)
    await db.commit()
    return {"id": str(group.id), "name": group.name, "totp_required": group.totp_required}


@router.patch("/roles/{name}")
async def patch_role(
    name: str,
    body: TotpFlagIn,
    db: DbSession,
    actor: AuthContext = require_permission("access", "change"),
) -> dict:
    role = await _load_role_for_edit(db, actor, name)
    if role.totp_required != body.totp_required:
        audit(db, actor_id=actor.person.id, entity_type="role", entity_id=name,
              action="role.update",
              changes={"totp_required": {"from": role.totp_required, "to": body.totp_required}})
        role.totp_required = body.totp_required
    await db.commit()
    return {"name": role.name, "totp_required": role.totp_required}


@router.put("/groups/{group_id}/members")
async def set_members(
    group_id: uuid.UUID,
    body: MembersIn,
    db: DbSession,
    actor: AuthContext = require_permission("access", "change"),
) -> dict:
    if await db.get(AccessGroup, group_id) is None:
        raise _err(404, "group_not_found")
    current = set(await db.scalars(
        select(AccessGroupMember.person_id)
        .where(AccessGroupMember.group_id == group_id)))
    desired = set(body.person_ids)
    for pid in desired - current:
        if not can_touch_rank(actor.access.max_rank,
                              await _target_max_rank(db, pid)):
            raise _err(403, "rank_too_low")
    for pid in current - desired:
        await db.execute(AccessGroupMember.__table__.delete().where(
            AccessGroupMember.group_id == group_id,
            AccessGroupMember.person_id == pid))
    for pid in desired - current:
        db.add(AccessGroupMember(group_id=group_id, person_id=pid,
                                 added_by=actor.person.id))
    audit(db, actor_id=actor.person.id, entity_type="access_group",
          entity_id=str(group_id), action="group.members",
          changes={"added": sorted(str(p) for p in desired - current),
                   "removed": sorted(str(p) for p in current - desired)})
    await db.commit()
    return {"members": len(desired)}


@router.put("/resources/{resource}/gates")
async def set_gates(
    resource: str,
    body: GatesIn,
    db: DbSession,
    actor: AuthContext = require_permission("access", "change"),
) -> dict:
    if resource not in shown_resources():
        raise _err(422, "unknown_resource")
    if resource in NOT_GATEABLE:
        raise _err(422, "resource_not_gateable")
    current = set(await db.scalars(
        select(ResourceGroupGate.group_id)
        .where(ResourceGroupGate.resource == resource)))
    desired = set(body.group_ids)
    for gid in desired - current:
        if await db.get(AccessGroup, gid) is None:
            raise _err(404, "group_not_found")
    for gid in current - desired:
        await db.execute(ResourceGroupGate.__table__.delete().where(
            ResourceGroupGate.resource == resource,
            ResourceGroupGate.group_id == gid))
    for gid in desired - current:
        db.add(ResourceGroupGate(resource=resource, group_id=gid))
    audit(db, actor_id=actor.person.id, entity_type="resource",
          entity_id=resource, action="resource.gates",
          changes={"added": sorted(str(g) for g in desired - current),
                   "removed": sorted(str(g) for g in current - desired)})
    await db.commit()
    return {"resource": resource, "gates": len(desired)}


class OverridesIn(BaseModel):
    overrides: dict[str, dict[str, bool | None]]


@router.get("/overrides/{person_id}")
async def get_overrides(
    person_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("access", "view"),
) -> dict:
    # same guard as GET /access/effective/{person_id}: access:view alone
    # doesn't gate WHOSE overrides you can read.
    if actor.access.max_rank < GATE_BYPASS_RANK and person_id != actor.person.id:
        raise _err(403, "not_your_record")
    out: dict = {}
    for o in await db.scalars(select(PermissionOverride).where(
            PermissionOverride.person_id == person_id,
            PermissionOverride.resource.not_in(hidden_resources()))):
        out.setdefault(o.resource, {})[o.action] = o.allow
    return {"person_id": str(person_id), "overrides": out}


@router.put("/overrides/{person_id}")
async def put_overrides(
    person_id: uuid.UUID,
    body: OverridesIn,
    db: DbSession,
    actor: AuthContext = require_permission("access", "change"),
) -> dict:
    if person_id == actor.person.id:
        raise _err(403, "cannot_target_self")
    if await db.get(Person, person_id) is None:
        raise _err(404, "person_not_found")
    if not can_touch_rank(actor.access.max_rank,
                          await _target_max_rank(db, person_id)):
        raise _err(403, "rank_too_low")
    shown = shown_resources()
    for res, actions in body.overrides.items():
        if res not in shown:
            raise _err(422, "unknown_resource")
        if shown[res].developer_only:
            raise _err(422, "developer_only_resource")
        for a in actions:
            if a not in ACTIONS:
                raise _err(422, "unknown_action")

    desired = {(res, a): v for res, actions in body.overrides.items()
               for a, v in actions.items() if v is not None}
    n_shown = len(desired)
    # The editor only sees shown resources, so the person's stored overrides
    # on hidden ones (Learning while it's off) go back in unchanged: never
    # deleted, never in the audit row.
    hidden = hidden_resources()
    if hidden:
        desired |= {(o.resource, o.action): o.allow for o in await db.scalars(
            select(PermissionOverride).where(PermissionOverride.person_id == person_id,
                                             PermissionOverride.resource.in_(hidden)))}
    changes = await apply_overrides(db, actor_id=actor.person.id,
                                    person_id=person_id, desired=desired)
    audit(db, actor_id=actor.person.id, entity_type="person",
          entity_id=str(person_id), action="override.set", changes=changes)
    await db.commit()
    return {"person_id": str(person_id), "overrides": n_shown}


# One copy plans and applies per target; the cap keeps a single request
# from turning into an unbounded write batch.
MAX_COPY_TARGETS = 200


class CopyIn(BaseModel):
    source_id: uuid.UUID
    target_ids: list[uuid.UUID]
    parts: list[str]
    mode: str = "replace"
    dry_run: bool = False


@router.post("/copy")
async def copy_access(
    body: CopyIn,
    db: DbSession,
    actor: AuthContext = require_permission("access", "change"),
) -> dict:
    """Copy one person's global roles / groups / overrides to others.
    Skips (self, no account, rank) are reported per target, never fatal."""
    if not actor.access.is_global:
        raise _err(403, "global_only")
    targets = list(dict.fromkeys(body.target_ids))
    if not targets:
        raise _err(422, "no_targets")
    if len(targets) > MAX_COPY_TARGETS:
        raise _err(422, "too_many_targets")
    parts = set(body.parts)
    if not parts:
        raise _err(422, "no_parts")
    if parts - set(PARTS):
        raise _err(422, "unknown_part")
    if body.mode not in MODES:
        raise _err(422, "unknown_mode")
    source = await db.get(Person, body.source_id)
    if source is None:
        raise _err(404, "person_not_found")

    _, rows, role_rows = await plan_copy(
        db, actor_id=actor.person.id, actor_rank=actor.access.max_rank,
        source_id=body.source_id, target_ids=targets, parts=parts, mode=body.mode)
    if not body.dry_run:
        changed = await apply_copy(db, actor_id=actor.person.id, rows=rows,
                                   parts=parts, role_rows=role_rows)
        for pid, diff in changed.items():
            audit(db, actor_id=actor.person.id, entity_type="person",
                  entity_id=str(pid), action="access.copy",
                  changes={"source_id": str(source.id),
                           "source_name": source.display_name,
                           "mode": body.mode, "parts": sorted(parts), **diff})
        await db.commit()
    return {"mode": body.mode, "parts": sorted(parts),
            "targets": [r.out() for r in rows], "applied": not body.dry_run}
