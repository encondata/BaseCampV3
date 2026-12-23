"""Row-scope filters: which ROWS a non-global actor may touch, per resource.
Composes with (does not replace) the action matrix.

A row passes only when the role the actor holds at THAT row's client or
partner grants the action (SS-675): a role at one organization never opens
another's rows, and neither does a worker's or external's own role, which
only opens their own row.

Client groups: at a client where the actor is restricted (an individual, or
a viewer with group chips; see `AccessInfo.restricted_clients`), assets and
roster rows are also filtered by their Owner group. `scope_conditions`
applies it to assets (through the asset_owner_current view: the newest
roster row per asset per client) and `roster_row_condition` to a move's
`initiative_assets` rows. Every surface uses these two helpers; none
rebuilds the rule inline.
"""

import uuid

import sqlalchemy as sa
from sqlalchemy.sql.elements import ColumnElement

from serversherpa.access.resolver import AccessInfo
from serversherpa.clientgroups.keys import is_blank_sql
from serversherpa.db.models import (
    Asset, Client, Initiative, InitiativeAsset, Partner, Person, WorkerProfile,
    asset_owner_current,
)

# resource -> anchor -> column carrying that anchor's id
SCOPE_COLUMNS = {
    "workers": {"partner": WorkerProfile.partner_id,
                "self": WorkerProfile.person_id},
    "clients": {"client": Client.id},
    "partners": {"partner": Partner.id},
    "users": {"self": Person.id},
    "assets": {"client": Asset.client_id},
    "initiatives": {"client": Initiative.client_id},
}


def scope_conditions(
    resource: str, access: AccessInfo, person_id: uuid.UUID,
    action: str = "view",
) -> ColumnElement | None:
    """The rows of `resource` on which the actor may do `action`. None =
    unrestricted (a global actor). sa.false() = no organization's role, nor
    their own, grants it. A write route that has already found the row
    viewable asks again with its own action."""
    if access.is_global:
        return None
    cols = SCOPE_COLUMNS.get(resource, {})
    conds: list[ColumnElement] = []
    clients = access.clients_with(resource, action) if "client" in cols else set()
    if clients:
        restricted = access.restricted_clients() if resource == "assets" else {}
        plain = sorted(clients - set(restricted))
        if plain:
            conds.append(cols["client"].in_(plain))
        for client_id, (tier, groups) in sorted(restricted.items()):
            if client_id not in clients:
                continue
            rule = _asset_rule(client_id, tier, groups)
            if rule is not None:
                conds.append(sa.and_(Asset.client_id == client_id, rule))
    partners = access.partners_with(resource, action) if "partner" in cols else set()
    if partners:
        conds.append(cols["partner"].in_(partners))
    if "self" in cols and access.self_can(resource, action):
        conds.append(cols["self"] == person_id)
    if not conds:
        return sa.false()
    return sa.or_(*conds)


def _asset_rule(client_id: uuid.UUID, tier: str,
                groups: frozenset[uuid.UUID]) -> ColumnElement | None:
    """Which of client C's assets a restricted actor sees, by the asset's
    newest roster row on C's moves (an asset on none of them counts as
    blank). None means none of them (an individual without chips)."""
    v = asset_owner_current.alias("aoc")
    gids = sorted(groups)
    on_asset = sa.and_(v.c.asset_id == Asset.id, v.c.client_id == client_id)
    if tier == "viewer":
        # hidden only when the Owner is set and not one of the chip groups
        # (an unmatched Owner counts as not in G)
        return ~sa.exists().where(
            on_asset, ~is_blank_sql(v.c.owner),
            sa.or_(v.c.owner_group_id.is_(None), v.c.owner_group_id.not_in(gids)))
    if not gids:
        return None
    return sa.exists().where(on_asset, v.c.owner_group_id.in_(gids))


def roster_row_condition(access: AccessInfo) -> ColumnElement | None:
    """The `initiative_assets` rows an actor may see by Owner group. None
    when no client is restricted. Rows on moves of unrestricted clients
    always pass; on a restricted client's moves a viewer sees blank Owners
    and its chip groups, an individual only its chip groups."""
    restricted = access.restricted_clients()
    if not restricted:
        return None
    conds: list[ColumnElement] = []
    for client_id, (tier, groups) in sorted(restricted.items()):
        gids = sorted(groups)
        in_groups = InitiativeAsset.owner_group_id.in_(gids) if gids else sa.false()
        allowed = (sa.or_(is_blank_sql(InitiativeAsset.owner), in_groups)
                   if tier == "viewer" else in_groups)
        client_moves = sa.select(Initiative.id).where(Initiative.client_id == client_id)
        conds.append(sa.or_(InitiativeAsset.initiative_id.not_in(client_moves), allowed))
    return sa.and_(*conds)


def is_restricted_at(access: AccessInfo, client_id: uuid.UUID | None) -> bool:
    """True when the actor sees only some groups' rows at this client."""
    return client_id is not None and client_id in access.restricted_clients()
