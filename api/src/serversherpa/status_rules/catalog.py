"""The single source of truth for rule semantics: operators, the
condition-field registry, and the typed action catalog. The API's
/status-rules/schema serializes THIS module; the portal renders that
payload — nothing else may define operators, fields, or actions.

Actions are real Python with validated params — never dynamic
table/field identifiers (V2's injection surface). apply() mutates ORM
objects already in the caller's session and never commits (the Notify
action instead records when it notified and leaves its notice for the
commit to announce, status_rules/notify.py); an action whose required
context is missing returns applied=False with a reason instead of
failing the scan.

An older scan never overwrites something newer (status_rules/recency.py):
an action that sets a status, a site or a location first asks whether
what is there now is newer than the scan (`_is_older`). If so it writes
nothing and says so; if not it writes and leaves the scan's time.

Everything the actions may write is locked once, before the first of them
runs and always in the same order (`lock_rows`), so each action says which
row it writes (`ActionDef.writes`)."""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.status_rules import notify
from serversherpa.status_rules.context import Context
from serversherpa.status_rules.recency import OLDER_REASON, is_older

# ── operators ────────────────────────────────────────────────────────


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _cmp(op: Callable[[float, float], bool]):
    def check(f: Any, v: str | None) -> bool:
        fn, vn = _num(f), _num(v)
        return fn is not None and vn is not None and op(fn, vn)
    return check


OPERATORS: dict[str, Callable[[Any, str | None], bool]] = {
    "equals": lambda f, v: (f is not None and v is not None
                            and str(f).lower() == str(v).lower()),
    "not_equals": lambda f, v: (f is not None and v is not None
                                and str(f).lower() != str(v).lower()),
    "contains": lambda f, v: (f is not None and v is not None
                              and str(v).lower() in str(f).lower()),
    "is_null": lambda f, v: f is None or f == "",
    "is_not_null": lambda f, v: f is not None and f != "",
    "greater_than": _cmp(lambda a, b: a > b),
    "greater_or_equal": _cmp(lambda a, b: a >= b),
    "less_than": _cmp(lambda a, b: a < b),
    "less_or_equal": _cmp(lambda a, b: a <= b),
}

_NO_VALUE_OPERATORS = {"is_null", "is_not_null"}


def evaluate_condition(field_value: Any, operator: str,
                       value: str | None) -> bool:
    check = OPERATORS.get(operator)
    return bool(check and check(field_value, value))


# ── condition fields ─────────────────────────────────────────────────


@dataclass(frozen=True)
class ConditionField:
    key: str
    label: str
    type: str                       # text | status | site | bool | number | uuid
    options_source: str | None = None   # 'status:<record_type>' | 'sites'
    # For a yes/no field: whether its column can be empty (NULL), so that "unknown" is a third
    # state beside Yes and No. The rule editor then also offers the empty checks (is null /
    # is not null); a yes/no field that is never empty offers "equals" alone. Other kinds of
    # field offer every operator whatever this says.
    nullable: bool = False


_FIELDS = [
    ConditionField("scan.scan_type", "Scan type", "status",
                   "status:scan"),
    ConditionField("scan.device_id", "Scan device", "text"),
    ConditionField("scan.site_id", "Scan site", "site", "sites"),
    ConditionField("scan.source", "Scan source", "text"),
    ConditionField("scan.operator_id", "Scan operator", "uuid"),
    # An off-move sighting runs only the rules that ask for it with
    # "equals true" (engine.apply_rules); every other rule skips it.
    ConditionField("scan.off_move", "Off-move sighting", "bool"),
    ConditionField("asset.status", "Asset status", "status", "status:asset"),
    ConditionField("asset.site_id", "Asset site", "site", "sites"),
    ConditionField("asset.client_id", "Asset client", "uuid"),
    # `bool | None` (a V2 import leaves it NULL): only is null / is not null ask for "unknown".
    ConditionField("asset.has_rails", "Asset has rails", "bool", nullable=True),
    ConditionField("container.status", "Container status", "status",
                   "status:container"),
    ConditionField("container.site_id", "Container site", "site", "sites"),
    ConditionField("person.id", "Matched person", "uuid"),
    ConditionField("initiative.initiative_type", "Initiative type", "status",
                   "status:initiative_type"),
    ConditionField("initiative.sub_type", "Initiative sub-type", "status",
                   "status:initiative_sub_type"),
    ConditionField("initiative.status", "Initiative status", "status",
                   "status:initiative"),
    ConditionField("initiative_asset.status", "Move asset status", "status",
                   "status:asset"),
    ConditionField("initiative_asset.disposition", "Move asset disposition",
                   "text"),
    ConditionField("initiative_asset.priority_wave", "Priority wave", "text"),
]
CONDITION_FIELDS: dict[str, ConditionField] = {f.key: f for f in _FIELDS}


def validate_condition(field_key: str, operator: str,
                       value: str | None) -> str | None:
    if field_key not in CONDITION_FIELDS:
        return "unknown_field"
    if operator not in OPERATORS:
        return "unknown_operator"
    if operator not in _NO_VALUE_OPERATORS and (value is None or value == ""):
        return "missing_value"
    return None


# ── typed actions ────────────────────────────────────────────────────


@dataclass(frozen=True)
class ActionOutcome:
    applied: bool
    reason: str | None = None


@dataclass(frozen=True)
class ParamField:
    name: str
    type: str                        # status | choice | bool | people | groups
    options: tuple[str, ...] = ()    # for choice
    options_source: str | None = None  # for status params: 'status:<type>'


ApplyFn = Callable[[AsyncSession, Context, dict], Awaitable[ActionOutcome]]


@dataclass(frozen=True)
class ActionDef:
    key: str
    label: str
    params: tuple[ParamField, ...]
    apply: ApplyFn
    writes: str | None = None        # the context row it writes (one of LOCK_ORDER)


_SKIP = ActionOutcome(applied=False)
_OLDER = ActionOutcome(False, OLDER_REASON)


def _touch(entity) -> None:
    entity.updated_at = datetime.now(UTC)


def _ru_str(ru: Decimal | None) -> str | None:
    if ru is None:
        return None
    text = format(ru.normalize(), "f")
    return f"RU{text.removesuffix('.0')}" if text.endswith(".0") else f"RU{text}"


# What actions write, in the order a scan locks it. A From-To import and a
# status edit on a move's roster go the same way.
LOCK_ORDER = ("asset", "initiative_asset", "container")


async def lock_rows(db, ctx, action_types) -> None:
    """Lock the context's rows that these actions may write, and read them
    again. The engine calls it once, before the scan's first action.

    The rows stay locked until the scan commits: an edit committing at this
    moment is waited for and seen, and nothing newer can land between
    `_is_older` and the write. The lock is the one the write takes anyway
    (FOR NO KEY UPDATE). The order never depends on how a rule lists its
    actions, so two transactions can't each hold what the other waits for.
    A replay runs its scans oldest first, never asks, and locks nothing
    early."""
    if ctx.replay:
        return
    written = {ACTIONS[t].writes for t in action_types if t in ACTIONS}
    for name in LOCK_ORDER:
        row = getattr(ctx, name)
        if name in written and row is not None:
            model = type(row)
            await db.scalar(select(model).where(model.id == row.id)
                            .with_for_update(key_share=True)
                            .execution_options(populate_existing=True))


def _is_older(ctx, row, stamp: str) -> bool:
    """Whether what this action would write is already set by something
    newer than the scan; `stamp` is the column of `row` that dates it. The
    row is locked and freshly read (`lock_rows`). A replay runs its scans
    oldest first and never asks."""
    return not ctx.replay and is_older(ctx.happened_at, getattr(row, stamp))


async def _set_asset_status(db, ctx, params) -> ActionOutcome:
    if ctx.asset is None:
        return ActionOutcome(False, "no_asset")
    if _is_older(ctx, ctx.asset, "status_at"):
        return _OLDER
    ctx.asset.status = params["status"]
    ctx.asset.status_at = ctx.happened_at
    _touch(ctx.asset)
    return ActionOutcome(True)


def _no_move_row(ctx) -> ActionOutcome:
    """Why a move-side action has no roster row to act on."""
    return ActionOutcome(False, "asset_not_on_scan_move"
                         if ctx.scan_named_move else "no_active_initiative")


async def _set_initiative_asset_status(db, ctx, params) -> ActionOutcome:
    if ctx.initiative_asset is None:
        return _no_move_row(ctx)
    if _is_older(ctx, ctx.initiative_asset, "status_at"):
        return _OLDER
    ctx.initiative_asset.status = params["status"]
    ctx.initiative_asset.status_at = ctx.happened_at
    _touch(ctx.initiative_asset)
    return ActionOutcome(True)


async def _set_container_status(db, ctx, params) -> ActionOutcome:
    if ctx.container is None:
        return ActionOutcome(False, "no_container")
    if _is_older(ctx, ctx.container, "status_at"):
        return _OLDER
    ctx.container.status = params["status"]
    ctx.container.status_at = ctx.happened_at
    _touch(ctx.container)
    return ActionOutcome(True)


async def _set_asset_location_from_scan(db, ctx, params) -> ActionOutcome:
    if ctx.asset is None:
        return ActionOutcome(False, "no_asset")
    # Older rows may predate the fields param — absent means both.
    fields = params.get("fields", "both")
    # Copy only what the scan actually carries. A manual keyboard edit's
    # scan has no site/location at all (see scans/manual.py) — without
    # this guard this action would blank out real location data on
    # every plain status edit. The same guard protects worker scans from
    # readers that were never configured with a site/location.
    copy_site = fields in ("site", "both") and ctx.scan.site_id is not None
    copy_location = fields in ("location", "both") and bool(ctx.scan.location_detail)
    if not (copy_site or copy_location):
        return ActionOutcome(False, "no_scan_location")
    if _is_older(ctx, ctx.asset, "location_at"):
        return _OLDER
    if copy_site:
        ctx.asset.site_id = ctx.scan.site_id
    if copy_location:
        ctx.asset.location_detail = ctx.scan.location_detail
    ctx.asset.location_at = ctx.happened_at
    _touch(ctx.asset)
    return ActionOutcome(True)


async def _set_asset_location_from_initiative(db, ctx, params) -> ActionOutcome:
    if ctx.asset is None:
        return ActionOutcome(False, "no_asset")
    if ctx.initiative_asset is None or ctx.initiative is None:
        return _no_move_row(ctx)
    side = params["side"]
    rack = getattr(ctx.initiative_asset, f"{side}_rack")
    ru = _ru_str(getattr(ctx.initiative_asset, f"{side}_ru"))
    parts = [p for p in (rack, ru) if p]
    if not parts:
        return ActionOutcome(False, "no_location_on_move_asset")
    if _is_older(ctx, ctx.asset, "location_at"):
        return _OLDER
    ctx.asset.location_detail = " ".join(parts)
    site_attr = ("origin_site_id" if side == "source"
                 else "destination_site_id")
    site = getattr(ctx.initiative, site_attr)
    if site is not None:
        ctx.asset.site_id = site
    ctx.asset.location_at = ctx.happened_at
    _touch(ctx.asset)
    return ActionOutcome(True)


async def _set_initiative_asset_verified(db, ctx, params) -> ActionOutcome:
    """Marking a side verified counts however late the scan arrives: the
    check did happen. Clearing it is refused when the row's status is
    newer. Neither dates the row: `status_at` is about its status."""
    if ctx.initiative_asset is None:
        return _no_move_row(ctx)
    verified = bool(params["value"])
    if not verified and _is_older(ctx, ctx.initiative_asset, "status_at"):
        return _OLDER
    setattr(ctx.initiative_asset, f"{params['side']}_verified", verified)
    _touch(ctx.initiative_asset)
    return ActionOutcome(True)


def _is_presence_read(scan) -> bool:
    """True only for a scan that came from an actual physical read (the
    worker always stamps raw_scan_id from the RawScan row it matched).
    A manual keyboard edit (scans/manual.py) never carries a raw_scan_id
    — it records intent, not a body-in-front-of-the-reader event."""
    return scan.raw_scan_id is not None


async def _touch_container_audit(db, ctx, params) -> ActionOutcome:
    if ctx.container is None:
        return ActionOutcome(False, "no_container")
    if not _is_presence_read(ctx.scan):
        return ActionOutcome(False, "not_a_presence_read")
    if _is_older(ctx, ctx.container, "last_audit_at"):
        return _OLDER
    ctx.container.last_audit_at = ctx.happened_at
    ctx.container.audit_by = ctx.scan.operator_id
    _touch(ctx.container)
    return ActionOutcome(True)


async def _clear_asset_location(db, ctx, params) -> ActionOutcome:
    if ctx.asset is None:
        return ActionOutcome(False, "no_asset")
    if _is_older(ctx, ctx.asset, "location_at"):
        return _OLDER
    ctx.asset.location_detail = ""
    ctx.asset.location_at = ctx.happened_at
    _touch(ctx.asset)
    return ActionOutcome(True)


async def _clear_asset_site(db, ctx, params) -> ActionOutcome:
    if ctx.asset is None:
        return ActionOutcome(False, "no_asset")
    if _is_older(ctx, ctx.asset, "location_at"):
        return _OLDER
    ctx.asset.site_id = None
    ctx.asset.location_at = ctx.happened_at
    _touch(ctx.asset)
    return ActionOutcome(True)


async def _set_asset_location_from_container(db, ctx, params) -> ActionOutcome:
    """ctx.container is the asset's CONTAINING container for asset
    matches (resolved by the engine); required here."""
    if ctx.asset is None:
        return ActionOutcome(False, "no_asset")
    if ctx.container is None:
        return ActionOutcome(False, "not_in_container")
    if _is_older(ctx, ctx.asset, "location_at"):
        return _OLDER
    ctx.asset.location_detail = ctx.container.name
    ctx.asset.location_at = ctx.happened_at
    _touch(ctx.asset)
    return ActionOutcome(True)


_SIDE = ParamField("side", "choice", options=("source", "destination"))
# Lane safety. The scan worker runs scans of different assets at the same
# time (scans/worker.py plan_groups). An action may write only the scan's
# asset, its move row, its container (or the matched container or person),
# or rows keyed by the rule and that thing. An action that writes anything
# shared needs plan_groups to group by it first. An action that writes the
# asset, the move row or the container names it (`writes`, for lock_rows).
_ACTION_LIST = [
    ActionDef("set_asset_status", "Set asset status",
              (ParamField("status", "status", options_source="status:asset"),),
              _set_asset_status, writes="asset"),
    ActionDef("set_initiative_asset_status", "Set move asset status",
              (ParamField("status", "status", options_source="status:asset"),),
              _set_initiative_asset_status, writes="initiative_asset"),
    ActionDef("set_container_status", "Set container status",
              (ParamField("status", "status",
                          options_source="status:container"),),
              _set_container_status, writes="container"),
    ActionDef("set_asset_location_from_scan",
              "Set asset location from the scan",
              (ParamField("fields", "choice", options=("site", "location", "both")),),
              _set_asset_location_from_scan, writes="asset"),
    ActionDef("set_asset_location_from_initiative",
              "Set asset location from move asset rack/RU", (_SIDE,),
              _set_asset_location_from_initiative, writes="asset"),
    ActionDef("set_initiative_asset_verified", "Mark move asset side verified",
              (_SIDE, ParamField("value", "bool")),
              _set_initiative_asset_verified, writes="initiative_asset"),
    ActionDef("touch_container_audit", "Record container audit touch", (),
              _touch_container_audit, writes="container"),
    ActionDef("clear_asset_location", "Clear asset location", (),
              _clear_asset_location, writes="asset"),
    ActionDef("clear_asset_site", "Clear asset site", (),
              _clear_asset_site, writes="asset"),
    ActionDef("set_asset_location_from_container",
              "Set asset location from its container", (),
              _set_asset_location_from_container, writes="asset"),
    # Last: the rule editor starts a new action on the first one. `people` and
    # `groups` are lists of person and notification group ids.
    ActionDef("notify", "Send a notification",
              (ParamField("people", "people"), ParamField("groups", "groups"),
               ParamField("watchers", "bool")),
              notify.apply),
]
ACTIONS: dict[str, ActionDef] = {a.key: a for a in _ACTION_LIST}


def _ids(value: Any) -> bool:
    """A people or groups param: a list of id strings, each spelled the way str(UUID) writes
    it (lowercase, hyphenated: the portal's pickers and summaries match ids as strings), and
    none named twice."""
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        return False
    try:
        spelled_alike = all(str(uuid.UUID(v)) == v for v in value)
    except ValueError:
        return False
    return spelled_alike and len(set(value)) == len(value)


def validate_action(action_type: str, params: dict) -> str | None:
    """Why these params don't fit the action, as a reason code, or None.
    Whether the people and groups a Notify action names exist is for the
    route to check (it has the database)."""
    action = ACTIONS.get(action_type)
    if action is None:
        return "unknown_action"
    for p in action.params:
        if p.name not in params:
            return "missing_param"
        if p.type == "choice" and params[p.name] not in p.options:
            return "bad_param"
        if p.type == "bool" and not isinstance(params[p.name], bool):
            return "bad_param"
        if p.type == "status" and not isinstance(params[p.name], str):
            return "bad_param"
        if p.type in ("people", "groups") and not _ids(params[p.name]):
            return "bad_param"
    if set(params) - {p.name for p in action.params}:
        return "bad_param"
    # a notification has to go to someone
    if action_type == "notify" and not (
            params["people"] or params["groups"] or params["watchers"]):
        return "notify_no_recipients"
    return None
