"""Effective-permission resolution. Precedence per resource x action:
hard gates (developer_only, anchor visibility) -> override -> group gate
-> role union; always_viewable floors view=true AFTER overrides/gates but
NEVER past a hard gate.

Each role counts only at its own organization (SS-675). The same cells are
worked out for all of a person's roles together ("anywhere": what the route
guards and /auth/me ask), and again for the roles they hold at each client,
at each partner, and for themself (`self`-anchored: worker, external). A row
that belongs to an organization is decided by the role there, never by one
held elsewhere. Overrides and access groups are about the person, so they
apply everywhere the person has a role."""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.access.defaults import GATE_BYPASS_RANK, TOP_RANK
from serversherpa.access.resources import ACTIONS, REGISTRY, hidden_roles
from serversherpa.db.models import (
    AccessGroupMember, ClientContactGroup, PermissionOverride, PersonRole,
    ResourceGroupGate, Role, RolePermission,
)


def can_touch_rank(actor_rank: int, target_rank: int) -> bool:
    """Strictly-below management; top rank may also manage peers."""
    return actor_rank >= TOP_RANK or target_rank < actor_rank


# role -> the (resource, action) pairs it grants
RoleGrants = dict[str, set[tuple[str, str]]]
# resource -> action -> allowed
Perms = dict[str, dict[str, bool]]


async def _grants_by_role(db: AsyncSession, role_names: set[str],
                          override: RoleGrants | None = None) -> RoleGrants:
    """What each of `role_names` grants (a role that grants nothing is left
    out). A role named in `override` grants exactly those pairs instead of
    its role_permissions rows — the matrix-preview hook."""
    override = override or {}
    by_role: RoleGrants = {name: set(override[name])
                           for name in role_names & set(override)}
    from_table = role_names - set(override)
    if from_table:
        for role, res, action in (await db.execute(
            select(RolePermission.role, RolePermission.resource, RolePermission.action)
            .where(RolePermission.role.in_(from_table)))).all():
            by_role.setdefault(role, set()).add((res, action))
    return by_role


async def role_grants(db: AsyncSession, role_names: set[str],
                      override: RoleGrants | None = None) -> dict[str, set[str]]:
    """resource -> granted actions for the union of `role_names`, with the
    `override` hook of `_grants_by_role`."""
    granted: dict[str, set[str]] = {}
    for pairs in (await _grants_by_role(db, role_names, override)).values():
        for res, action in pairs:
            granted.setdefault(res, set()).add(action)
    return granted


@dataclass
class AccessInfo:
    """One person's resolved access.

    `perms`, `max_rank`, `role_names`, `anchors`, `client_ids` and
    `partner_ids` say what holds ANYWHERE: `can()` True means some role
    grants the action somewhere. They never decide a row of an organization
    on their own. That is the `client_perms`, `partner_perms` and `org_ranks`
    of the role held there (`can_at`, `rank_at`, `clients_with`,
    `partners_with`), or `self_perms` for the person's own row (`self_can`).
    A missing organization means no role there, so nothing is allowed."""

    perms: Perms = field(default_factory=dict)
    max_rank: int = 0
    role_names: list[str] = field(default_factory=list)
    anchors: set[str] = field(default_factory=set)
    client_ids: set[uuid.UUID] = field(default_factory=set)
    partner_ids: set[uuid.UUID] = field(default_factory=set)
    is_global: bool = False
    # client_id / partner_id -> what the person's role there allows
    client_perms: dict[uuid.UUID, Perms] = field(default_factory=dict)
    partner_perms: dict[uuid.UUID, Perms] = field(default_factory=dict)
    # what their `self`-anchored roles (worker, external) allow; {} with none
    self_perms: Perms = field(default_factory=dict)
    # client_id or partner_id -> the highest rank the person holds there
    org_ranks: dict[uuid.UUID, int] = field(default_factory=dict)
    # the highest rank of the roles tied to no organization
    base_rank: int = 0
    # client_id -> tier key at that client ("owner", "admin", "viewer" or
    # "individual"), the highest-ranked client_* role when there are two
    client_tiers: dict[uuid.UUID, str] = field(default_factory=dict)
    # client_id -> the client groups this person is limited to there (chips)
    client_group_ids: dict[uuid.UUID, frozenset[uuid.UUID]] = field(default_factory=dict)

    def can(self, resource: str, action: str) -> bool:
        """Allowed somewhere. For a row of an organization, ask `can_at`."""
        return self.perms.get(resource, {}).get(action, False)

    def clients_with(self, resource: str, action: str) -> set[uuid.UUID]:
        """The clients where the person's role there allows the action."""
        return _orgs_with(self.client_perms, resource, action)

    def partners_with(self, resource: str, action: str) -> set[uuid.UUID]:
        """The partners where the person's role there allows the action."""
        return _orgs_with(self.partner_perms, resource, action)

    def self_can(self, resource: str, action: str) -> bool:
        """Allowed on the person's own row, by their own (`self`) roles."""
        return self.self_perms.get(resource, {}).get(action, False)

    def can_at(self, resource: str, action: str, org_id: uuid.UUID) -> bool:
        """Allowed at this client or partner, by the role held there. A
        global actor's roles count everywhere."""
        if self.is_global:
            return self.can(resource, action)
        perms = self.client_perms.get(org_id) or self.partner_perms.get(org_id) or {}
        return perms.get(resource, {}).get(action, False)

    def rank_at(self, org_id: uuid.UUID) -> int:
        """The person's rank at this client or partner: their role there or
        one tied to no organization, whichever is higher. A global actor's
        is their highest."""
        if self.is_global:
            return self.max_rank
        return max(self.base_rank, self.org_ranks.get(org_id, 0))

    def restricted_clients(self) -> dict[
            uuid.UUID, tuple[Literal["viewer", "individual"], frozenset[uuid.UUID]]]:
        """The clients where this person sees only some groups' assets: every
        client where they are an individual, and every client where they are
        a viewer with at least one chip. Empty for global actors; owners,
        admins and unchipped viewers are never restricted."""
        if self.is_global:
            return {}
        out: dict[uuid.UUID, tuple[Literal["viewer", "individual"],
                                   frozenset[uuid.UUID]]] = {}
        for client_id, tier in self.client_tiers.items():
            groups = self.client_group_ids.get(client_id, frozenset())
            if tier == "individual":
                out[client_id] = ("individual", groups)
            elif tier == "viewer" and groups:
                out[client_id] = ("viewer", groups)
        return out


def _orgs_with(org_perms: dict[uuid.UUID, Perms], resource: str,
               action: str) -> set[uuid.UUID]:
    return {org_id for org_id, perms in org_perms.items()
            if perms.get(resource, {}).get(action, False)}


def _cells(roles: set[str], anchors: set[str], rank: int, by_role: RoleGrants,
           overrides: Perms, gated_resources: set[str], member_ok: set[str]) -> Perms:
    """The permission cells of one set of a person's roles, held through
    `anchors` with `rank` the highest among them: all their roles, the ones
    at one client or partner, or their `self` ones. The module docstring has
    the precedence. `overrides`, `gated_resources` and `member_ok` are the
    person's, whichever set is asked about."""
    granted = {pair for role in roles for pair in by_role.get(role, ())}
    perms: Perms = {}
    for res_id, res in REGISTRY.items():
        cell = {a: False for a in ACTIONS}
        hard_blocked = (
            (res.developer_only and "developer" not in roles)
            or not (res.visible_to & anchors)
        )
        if not hard_blocked:
            gate_blocks = (res_id in gated_resources
                           and res_id not in member_ok
                           and rank < GATE_BYPASS_RANK)
            for action in ACTIONS:
                ov = overrides.get(res_id, {}).get(action)
                if ov is not None:
                    cell[action] = ov
                elif gate_blocks:
                    cell[action] = False
                else:
                    cell[action] = (res_id, action) in granted
            if res.always_viewable:
                cell["view"] = True
        perms[res_id] = cell
    return perms


def _assemble(grants, by_role: RoleGrants, overrides: Perms,
              gated_resources: set[str], member_ok: set[str],
              chips: dict[uuid.UUID, frozenset[uuid.UUID]] | None = None) -> AccessInfo:
    """One person's AccessInfo from their loaded rows: `grants` are their
    (role, client_id, partner_id, rank, scope_anchor) rows, `by_role` what
    each role grants, `overrides` their permission overrides,
    `gated_resources` every group-gated resource, `member_ok` the gated
    resources one of their groups opens and `chips` their client group
    chips per client. Shared by `resolve_access` and `resolve_access_many`,
    so the two can't disagree."""
    info = AccessInfo(client_group_ids=dict(chips or {}))
    tier_rank: dict[uuid.UUID, int] = {}
    client_roles: dict[uuid.UUID, set[str]] = {}
    partner_roles: dict[uuid.UUID, set[str]] = {}
    self_roles: set[str] = set()
    self_rank = 0
    for role, client_id, partner_id, rank, anchor in grants:
        info.role_names.append(role)
        info.max_rank = max(info.max_rank, rank)
        info.anchors.add(anchor)
        if anchor == "client" and client_id:
            info.client_ids.add(client_id)
            client_roles.setdefault(client_id, set()).add(role)
            info.org_ranks[client_id] = max(info.org_ranks.get(client_id, 0), rank)
            if role.startswith("client_") and rank > tier_rank.get(client_id, -1):
                tier_rank[client_id] = rank
                info.client_tiers[client_id] = role.removeprefix("client_")
        elif anchor == "partner" and partner_id:
            info.partner_ids.add(partner_id)
            partner_roles.setdefault(partner_id, set()).add(role)
            info.org_ranks[partner_id] = max(info.org_ranks.get(partner_id, 0), rank)
        else:
            info.base_rank = max(info.base_rank, rank)
            if anchor == "self":
                self_roles.add(role)
                self_rank = max(self_rank, rank)
    info.role_names = sorted(set(info.role_names))
    info.is_global = "global" in info.anchors

    def cells(roles: set[str], anchors: set[str], rank: int) -> Perms:
        return _cells(roles, anchors, rank, by_role, overrides, gated_resources, member_ok)

    info.perms = cells(set(info.role_names), info.anchors, info.max_rank)
    info.client_perms = {org_id: cells(roles, {"client"}, info.org_ranks[org_id])
                         for org_id, roles in client_roles.items()}
    info.partner_perms = {org_id: cells(roles, {"partner"}, info.org_ranks[org_id])
                          for org_id, roles in partner_roles.items()}
    if self_roles:
        info.self_perms = cells(self_roles, {"self"}, self_rank)
    return info


def _grants_query():
    """The live role grants. A hidden role (learning_admin while Learning
    is off) is inert: its holders keep the row, but it adds no role name,
    rank, anchor or permission until Learning is on again."""
    q = (select(PersonRole.person_id, PersonRole.role, PersonRole.client_id,
                PersonRole.partner_id, Role.rank, Role.scope_anchor)
         .join(Role, Role.name == PersonRole.role)
         .where(PersonRole.revoked_at.is_(None)))
    if hidden := hidden_roles():
        q = q.where(PersonRole.role.not_in(hidden))
    return q


def _chips_query():
    return select(ClientContactGroup.person_id, ClientContactGroup.client_id,
                  ClientContactGroup.group_id)


def _collect_chips(rows) -> dict[uuid.UUID, dict[uuid.UUID, frozenset[uuid.UUID]]]:
    """person_id -> client_id -> chip group ids, from `_chips_query` rows."""
    acc: dict[uuid.UUID, dict[uuid.UUID, set[uuid.UUID]]] = {}
    for pid, client_id, group_id in rows:
        acc.setdefault(pid, {}).setdefault(client_id, set()).add(group_id)
    return {pid: {cid: frozenset(g) for cid, g in by_client.items()}
            for pid, by_client in acc.items()}


async def resolve_access(db: AsyncSession, person_id: uuid.UUID, *,
                         role_grants_override: RoleGrants | None = None) -> AccessInfo:
    grants = [tuple(row[1:]) for row in (await db.execute(
        _grants_query().where(PersonRole.person_id == person_id))).all()]
    by_role = await _grants_by_role(db, {row[0] for row in grants}, role_grants_override)

    overrides: Perms = {}
    for res, action, allow in (await db.execute(
        select(PermissionOverride.resource, PermissionOverride.action,
               PermissionOverride.allow)
        .where(PermissionOverride.person_id == person_id)
    )).all():
        overrides.setdefault(res, {})[action] = allow

    gated_resources: set[str] = set()
    member_ok: set[str] = set()
    gates = (await db.execute(select(ResourceGroupGate.resource,
                                     ResourceGroupGate.group_id))).all()
    if gates:
        gated_resources = {res for res, _ in gates}
        my_groups = set(await db.scalars(
            select(AccessGroupMember.group_id)
            .where(AccessGroupMember.person_id == person_id)))
        member_ok = {res for res, gid in gates if gid in my_groups}

    chips: dict[uuid.UUID, frozenset[uuid.UUID]] = {}
    if any(row[4] == "client" for row in grants):
        chips = _collect_chips((await db.execute(
            _chips_query().where(ClientContactGroup.person_id == person_id))).all()
        ).get(person_id, {})

    return _assemble(grants, by_role, overrides, gated_resources, member_ok, chips)


async def resolve_access_many(db: AsyncSession,
                              person_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, AccessInfo]:
    """`resolve_access` for many people at once — the same result for each,
    in a fixed number of queries (at most six) however many there are.
    For fan-outs that check many people's access in one request."""
    ids = list(dict.fromkeys(person_ids))
    if not ids:
        return {}
    grants: dict[uuid.UUID, list[tuple]] = {pid: [] for pid in ids}
    for pid, *row in (await db.execute(
            _grants_query().where(PersonRole.person_id.in_(ids)))).all():
        grants[pid].append(tuple(row))

    by_role = await _grants_by_role(
        db, {row[0] for rows in grants.values() for row in rows})

    overrides: dict[uuid.UUID, Perms] = {pid: {} for pid in ids}
    for pid, res, action, allow in (await db.execute(
        select(PermissionOverride.person_id, PermissionOverride.resource,
               PermissionOverride.action, PermissionOverride.allow)
        .where(PermissionOverride.person_id.in_(ids))
    )).all():
        overrides[pid].setdefault(res, {})[action] = allow

    gated_resources: set[str] = set()
    groups: dict[uuid.UUID, set[uuid.UUID]] = {pid: set() for pid in ids}
    gates = (await db.execute(select(ResourceGroupGate.resource,
                                     ResourceGroupGate.group_id))).all()
    if gates:
        gated_resources = {res for res, _ in gates}
        for pid, gid in (await db.execute(
            select(AccessGroupMember.person_id, AccessGroupMember.group_id)
            .where(AccessGroupMember.person_id.in_(ids)))).all():
            groups[pid].add(gid)

    chips: dict[uuid.UUID, dict[uuid.UUID, frozenset[uuid.UUID]]] = {}
    client_pids = [pid for pid in ids if any(row[4] == "client" for row in grants[pid])]
    if client_pids:
        chips = _collect_chips((await db.execute(
            _chips_query().where(ClientContactGroup.person_id.in_(client_pids)))).all())

    out: dict[uuid.UUID, AccessInfo] = {}
    for pid in ids:
        member_ok = {res for res, gid in gates if gid in groups[pid]}
        out[pid] = _assemble(grants[pid], by_role, overrides[pid],
                             gated_resources, member_ok, chips.get(pid, {}))
    return out
