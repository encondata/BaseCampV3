"""Resource registry — the code-side list of app surfaces access control
knows about. Deploys introduce resources; the DB stores only grants."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Protocol

from sqlalchemy import ColumnElement, or_

from serversherpa.config import learning_on
from serversherpa.db.models import AuditLog, PersonRole
from serversherpa.learning import LEARNING_ADMIN_ROLE

ACTIONS: tuple[str, ...] = ("view", "add", "change", "delete")


@dataclass(frozen=True)
class Resource:
    id: str
    label: str
    routes: tuple[str, ...] = ()
    # which scope anchors can see this resource at all (hard gate)
    visible_to: frozenset[str] = field(
        default_factory=lambda: frozenset({"global"}))
    developer_only: bool = False
    always_viewable: bool = False


_RESOURCES = [
    Resource("dashboard", "Dashboard", routes=("/",),
             visible_to=frozenset({"global", "client", "partner", "self"})),
    Resource("users", "Users", routes=("/people/users",),
             # "self" so a per-person override can let an external-anchored
             # contact see their own /external row — no role grants "users"
             # by default for self/client/partner anchors, so this alone
             # doesn't widen anyone's access.
             #
             # Write-side note: visible_to gates the whole resource, not
             # individual actions — a users:change/add/delete override
             # handed to a non-global (self/client/partner-anchored)
             # person would pass require_permission() here too, not just
             # view. The users-router's mutating endpoints (reset-password,
             # disable/enable/unlock, profile PATCH, create) enforce rank
             # only and have no row-level scope, so they each additionally
             # require actor.access.is_global outright rather than relying
             # on this hard gate to keep non-global actors out.
             visible_to=frozenset({"global", "self"})),
    Resource("workers", "Workers", routes=("/people/workers",),
             visible_to=frozenset({"global", "partner", "self"})),
    Resource("clients", "Clients", routes=("/stakeholders/clients",),
             visible_to=frozenset({"global", "client"})),
    Resource("partners", "Partners", routes=("/stakeholders/partners",),
             visible_to=frozenset({"global", "partner"})),
    Resource("sites", "Sites", routes=("/sites",),
             # internal-only: no client/partner-anchored actor may see this
             # resource, even via a per-person override — the hard gate in
             # resolver.py blocks on visible_to before overrides are read.
             visible_to=frozenset({"global"})),
    Resource("assets", "Assets", routes=("/assets",),
             # client-visible: client org roles see their own org's assets
             # read-only via SCOPE_COLUMNS; writes are globally anchored.
             visible_to=frozenset({"global", "client"})),
    Resource("asset_models", "Makes / Models", routes=("/assets/models",),
             # internal-only: the catalog (incl. the knowledge field) is house
             # IP. Asset payloads embed a read-only model summary instead.
             visible_to=frozenset({"global"})),
    Resource("containers", "Containers", routes=("/logistics/containers",),
             # internal-only, like sites — no client/partner visibility.
             visible_to=frozenset({"global"})),
    Resource("trucks", "Trucks / Shipments", routes=("/logistics/trucks",),
             visible_to=frozenset({"global"})),
    Resource("warehouse", "Warehouse", routes=("/logistics/warehouse",),
             visible_to=frozenset({"global"})),
    Resource("initiatives", "Initiatives", routes=("/initiatives",),
             # client-visible: client org roles see their own org's
             # initiatives read-only via SCOPE_COLUMNS (the client
             # work-history view); writes stay globally anchored.
             visible_to=frozenset({"global", "client"})),
    Resource("scans", "Scans", routes=("/admin/scans",),
             # internal-only Admin forensic surface, same posture as audit.
             visible_to=frozenset({"global"})),
    Resource("status_rules", "Status rules", routes=("/admin/status-rules",),
             # internal-only Admin automation surface, same posture as scans.
             visible_to=frozenset({"global"})),
    Resource("scanning_hardware", "Scanning hardware",
             routes=("/hardware/fixed-readers", "/hardware/kiosks",
                     "/hardware/routers"),
             # internal-only: device fleet records are house operations data.
             visible_to=frozenset({"global"})),
    Resource("labels", "Labels",
             routes=("/labels/print", "/labels/templates", "/labels/generate",
                     "/labels/printers"),
             visible_to=frozenset({"global"})),
    Resource("reports", "Reports", routes=("/reports",),
             visible_to=frozenset({"global"})),
    Resource("time", "Time", routes=("/people/time",),
             visible_to=frozenset({"global"})),
    Resource("attachments", "Files & attachments",
             visible_to=frozenset({"global", "client", "partner"})),
    Resource("settings", "Settings", routes=("/settings",)),
    Resource("access", "Access control", routes=("/access",),
             always_viewable=True),
    Resource("audit", "Audit log", routes=("/audit",)),
    Resource("devtools", "Developer tools", developer_only=True),
    Resource("notifications", "Notifications", routes=("/system/notifications",)),
    # /ai/chat is a backend API endpoint, not a frontend page route (unlike
    # the routes= entries above), so it's left out of the route map.
    # The AI tools' flat can()-based gate (see ai/tools.py) is safe only
    # because this resource keeps the default visible_to = {"global"} — it
    # has no scope-aware row filtering, so do not widen visible_to here.
    Resource("ai", "AI assistant"),
    # The kiosk app (kiosk/): who may sign in to a kiosk (password login
    # with client="kiosk", approving a phone pairing, the heartbeat).
    # Not a portal page, so no routes. Workers are self-anchored, hence
    # "self" in visible_to; no client/partner role holds it by default.
    Resource("kiosk", "Kiosk", visible_to=frozenset({"global", "self"})),
    # The wiki portal (wiki/): client_owner/admin/viewer, vendor_*, and
    # worker/external roles all hold wiki:view by default — every anchor
    # kind needs to clear this hard gate.
    Resource("wiki", "Wiki",
             visible_to=frozenset({"global", "client", "partner", "self"})),
    # The learning portal's manager surface (documents, packets, rules,
    # sign-offs). Managers are learning:<action> OR global wiki:delete —
    # see learning/access.py. Workers sign through access codes, not roles.
    Resource("learning", "Learning", routes=("/learning",),
             visible_to=frozenset({"global"})),
    # An initiative's Project plan tab (plans/): view = see the tab and plans,
    # add = create or import a plan and save a template, change = edit tasks,
    # progress, settings, lock and baseline, delete = delete a plan or a
    # template. A tab, not a page, so no routes. Internal users only; every
    # plan route also checks the actor can see the initiative.
    Resource("project_plans", "Project plans", visible_to=frozenset({"global"})),
    # The Devices app-distribution service (devices/): view = sign in, add an
    # iPhone, install; add = upload; change = notes, make current, Apple
    # settings; delete = delete versions, disable devices. Reached through the
    # service, not a portal page, so no routes. Internal users only.
    Resource("app_distribution", "Apps", visible_to=frozenset({"global"})),
]

REGISTRY: dict[str, Resource] = {r.id: r for r in _RESOURCES}
ROUTE_RESOURCE: dict[str, str] = {
    route: r.id for r in _RESOURCES for route in r.routes}


# ── what an environment with Learning off hides ──
# Read on every call, never cached: SS_APPS can change under a test. The
# resolver keeps the full REGISTRY (learning/access.py relies on it) but
# ignores the hidden roles a person holds; these serve the views that list
# resources and roles, and the saves that replace a whole set, which keep
# the hidden entries they can't see.

def hidden_resources() -> frozenset[str]:
    """Resources no view shows and no save accepts: `learning` while
    Learning is off. Their stored grants, overrides and gates stay."""
    return frozenset() if learning_on() else frozenset({"learning"})


def shown_resources() -> dict[str, Resource]:
    """REGISTRY without the hidden resources, in registry order."""
    hidden = hidden_resources()
    return {rid: r for rid, r in REGISTRY.items() if rid not in hidden}


def hidden_roles() -> frozenset[str]:
    """Roles left out of every role list and picker and refused as a new
    grant: `learning_admin` while Learning is off. Whoever holds one keeps
    it, but it is inert: it grants nothing (the resolver and the wiki's
    grant matcher ignore it) until Learning is on again."""
    return frozenset() if learning_on() else frozenset({LEARNING_ADMIN_ROLE})


def live_role_filter() -> tuple[ColumnElement[bool], ...]:
    """Where-clauses that leave out the hidden roles a person holds:
    `PersonRole.role NOT IN hidden_roles()` while one is hidden, none
    otherwise. Every query that reads people's roles outside the resolver
    (badges, exports, 2FA, recipient lists, plan staff) splats it into its
    `.where(...)`, so a hidden role is inert there too; the resolver's
    `_grants_query` is the same rule."""
    hidden = hidden_roles()
    return (PersonRole.role.not_in(hidden),) if hidden else ()


class _Grant(Protocol):
    principal_type: str
    principal_id: str | None


def is_hidden_grant(principal_type: str, principal_id: str | None) -> bool:
    """A wiki grant to a hidden role (learning_admin while Learning is off):
    it matches nobody, every grant list sent out leaves it out, and every
    save that replaces a set of grants keeps it as stored."""
    return principal_type == "role" and principal_id in hidden_roles()


def split_hidden_grants[G: _Grant, S: _Grant](
        existing: Iterable[G], sent: Iterable[S]) -> tuple[list[G], list[G], list[S]]:
    """A whole-set grant save, split around the hidden grants: `(kept,
    replaced, sent)` — the stored hidden grants, which stay as they are;
    the other stored grants, which the save replaces; and the sent grants
    without any to a kept principal (the editor never saw it, so one sent
    back is ignored)."""
    existing = list(existing)
    kept = [g for g in existing if is_hidden_grant(g.principal_type, g.principal_id)]
    kept_keys = {(g.principal_type, g.principal_id) for g in kept}
    replaced = [g for g in existing if (g.principal_type, g.principal_id) not in kept_keys]
    return kept, replaced, [g for g in sent
                            if (g.principal_type, g.principal_id) not in kept_keys]


def shown_role_names(names: Iterable[str]) -> list[str]:
    """`names` without the hidden roles, in their order."""
    hidden = hidden_roles()
    return [n for n in names if n not in hidden]


def shown_perms(perms: dict[str, dict[str, bool]]) -> dict[str, dict[str, bool]]:
    """A resolved perms map as sent to a client: hidden resources left out.
    Only for output; the server's own checks keep the full map."""
    hidden = hidden_resources()
    return {res: acts for res, acts in perms.items() if res not in hidden}


# ── the audit views ──
# Only what the views send changes; the stored rows never do.

def shown_audit_rows() -> tuple[ColumnElement[bool], ...]:
    """Where-clauses that leave out the audit rows about a hidden role or
    resource (learning_admin's matrix and 2FA changes, the learning
    resource's gates) while one is hidden; none otherwise."""
    return tuple(
        or_(AuditLog.entity_type != kind, AuditLog.entity_id.is_(None),
            AuditLog.entity_id.not_in(names))
        for kind, names in (("role", hidden_roles()), ("resource", hidden_resources()))
        if names)


def shown_audit_changes(changes: dict) -> dict:
    """An audit row's `changes` as a view sends them while a role or
    resource is hidden: hidden role names left out of role lists (role.set,
    access.copy, demote), and a hidden resource's cells left out of matrix
    and override changes (`learning:<action>` strings and keys, `learning`
    keys, override rows on `learning`). Unchanged while nothing is hidden."""
    roles, resources = hidden_roles(), hidden_resources()
    if not roles and not resources:
        return changes
    cells = {f"{res}:{action}" for res in resources for action in ACTIONS}

    def hidden(value: object) -> bool:
        if isinstance(value, str):
            return value in roles or value in resources or value in cells
        return isinstance(value, dict) and value.get("resource") in resources

    def shown(value: object) -> object:
        if isinstance(value, list):
            return [shown(v) for v in value if not hidden(v)]
        if isinstance(value, dict):
            return {k: shown(v) for k, v in value.items() if not hidden(k) and not hidden(v)}
        return value

    return shown(changes)
