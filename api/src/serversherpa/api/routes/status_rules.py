"""Status rules CRUD — the /admin/status-rules backing. Rules are
validated against the code-side catalog at save time (the same catalog
the worker executes — one source of truth); status-typed action params
are additionally checked against the vocabulary here, where we have a
DB, and so are the people and notification groups a Notify action names.
A rule's answer carries the names of those people and groups (`names`),
for a viewer who may not list them.
PUT replaces children wholesale: child ids are not stable and nothing may
reference them. All writes audit through services.audit."""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from serversherpa.api.deps import AuthContext, DbSession, require_permission
from serversherpa.api.schemas import (
    StatusRuleExecStat, StatusRuleExecutionItem, StatusRuleIn, StatusRuleOut,
    StatusRulePatch,
)
from serversherpa.db.models import (
    NotificationGroup, Person, ProcessedScan, Site, StatusRule, StatusRuleAction,
    StatusRuleCondition, StatusRuleExecution, StatusValue,
)
from serversherpa.db.ordering import natural
from serversherpa.services.audit import audit
from serversherpa.status.availability import is_developer, pickable_asset_statuses
from serversherpa.status_rules.catalog import (
    ACTIONS, CONDITION_FIELDS, OPERATORS, validate_action, validate_condition,
)
from serversherpa.status_rules.engine import invalidate_cache

router = APIRouter(prefix="/status-rules", tags=["status-rules"])


def _err(status: int, code: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, **extra})


def _out(rule: StatusRule, names: dict[str, str]) -> dict:
    """The rule as the API answers it. `names` is what _names() found for every rule in the
    response; the rule keeps the entries for the ids it names itself."""
    return {
        "id": rule.id, "name": rule.name, "description": rule.description,
        "trigger_status": rule.trigger_status,
        "trigger_match_type": rule.trigger_match_type,
        "priority": rule.priority, "enabled": rule.enabled,
        "conditions": [{"field": c.field, "operator": c.operator,
                        "value": c.value} for c in rule.conditions],
        "actions": [{"action_type": a.action_type, "params": a.params}
                    for a in rule.actions],
        "names": {value: names[value] for param in ("people", "groups")
                  for value in _chosen(rule, param) if value in names},
        "created_at": rule.created_at, "updated_at": rule.updated_at,
    }


async def _vocab_keys(db: DbSession, record_type: str) -> set[str]:
    return set((await db.scalars(select(StatusValue.key).where(
        StatusValue.record_type == record_type))).all())


# The param types that name rows: the table each names, and the reason when
# one of the names is not there. A group deleted later just drops out.
_NAMED = {"people": (Person, "unknown_person"),
          "groups": (NotificationGroup, "unknown_group")}


async def _all_exist(db: DbSession, model, ids: list[str]) -> bool:
    """Whether every id (validated id strings) is a row of `model`."""
    wanted = {uuid.UUID(value) for value in ids}
    if not wanted:
        return True
    found = set(await db.scalars(select(model.id).where(model.id.in_(wanted))))
    return found == wanted


def _chosen(rule: StatusRule, param: str) -> list[str]:
    """The ids the rule's Notify action chooses in `param` ("people" or "groups"), as saved."""
    return [value for action in rule.actions if action.action_type == "notify"
            for value in action.params.get(param) or () if isinstance(value, str)]


def _wanted(rules: Sequence[StatusRule], param: str) -> set[uuid.UUID]:
    """The ids the rules' Notify actions choose in `param`. A saved value that is no id names
    nobody, so it is left out (one bad rule must not take the whole list down)."""
    wanted = set()
    for rule in rules:
        for value in _chosen(rule, param):
            try:
                wanted.add(uuid.UUID(value))
            except ValueError:
                continue
    return wanted


async def _names(db: DbSession, rules: Sequence[StatusRule]) -> dict[str, str]:
    """The name of each person (Person.display_name) and notification group the rules' Notify
    actions choose, by id as a string: one query per kind for all the rules, not one per rule.
    An id that names nobody (a group deleted since the rule was saved) has no entry."""
    names: dict[str, str] = {}
    if people := _wanted(rules, "people"):
        found = await db.scalars(select(Person).where(Person.id.in_(people)))
        names.update({str(person.id): person.display_name for person in found})
    if groups := _wanted(rules, "groups"):
        found = await db.execute(select(NotificationGroup.id, NotificationGroup.name)
                                 .where(NotificationGroup.id.in_(groups)))
        names.update({str(group_id): name for group_id, name in found})
    return names


async def _answer(db: DbSession, rule: StatusRule) -> dict:
    """One rule as the API answers it."""
    return _out(rule, await _names(db, [rule]))


async def _validate(db: DbSession, body: StatusRuleIn) -> None:
    if body.trigger_status not in await _vocab_keys(db, "asset"):
        raise _err(422, "bad_trigger", field="trigger_status")
    if body.trigger_match_type not in await _vocab_keys(db, "processed_scan"):
        raise _err(422, "bad_trigger", field="trigger_match_type")
    for i, c in enumerate(body.conditions):
        code = validate_condition(c.field, c.operator, c.value)
        if code:
            raise _err(422, "bad_condition", index=i, reason=code)
    notifies = False
    for i, a in enumerate(body.actions):
        # One Notify action per rule: its repeat guard is per rule and thing, so a second
        # one would never be heard.
        if a.action_type == "notify":
            if notifies:
                raise _err(422, "bad_action", index=i, reason="notify_twice")
            notifies = True
        code = validate_action(a.action_type, a.params)
        if code:
            raise _err(422, "bad_action", index=i, reason=code)
        # status-typed params must be real vocabulary keys, and the people
        # and groups a param names must exist.
        action = ACTIONS[a.action_type]
        for p in action.params:
            if p.type == "status":
                record_type = p.options_source.removeprefix("status:")
                if a.params[p.name] not in await _vocab_keys(db, record_type):
                    raise _err(422, "bad_action", index=i,
                               reason="unknown_status_key")
            elif p.type in _NAMED:
                model, reason = _NAMED[p.type]
                if not await _all_exist(db, model, a.params[p.name]):
                    raise _err(422, "bad_action", index=i, reason=reason)


def _children(body: StatusRuleIn) -> tuple[list, list]:
    conditions = [StatusRuleCondition(position=i, field=c.field,
                                      operator=c.operator, value=c.value)
                  for i, c in enumerate(body.conditions, 1)]
    actions = [StatusRuleAction(position=i, action_type=a.action_type,
                                params=a.params)
               for i, a in enumerate(body.actions, 1)]
    return conditions, actions


_LOAD = (selectinload(StatusRule.conditions),
         selectinload(StatusRule.actions))


async def _get(db: DbSession, rule_id: uuid.UUID) -> StatusRule:
    rule = await db.scalar(select(StatusRule).options(*_LOAD)
                           .where(StatusRule.id == rule_id))
    if rule is None:
        raise _err(404, "rule_not_found")
    return rule


@router.get("", response_model=list[StatusRuleOut])
async def list_rules(
    db: DbSession,
    actor: AuthContext = require_permission("status_rules", "view"),
) -> list[dict]:
    rules = (await db.scalars(
        select(StatusRule).options(*_LOAD)
        .order_by(StatusRule.priority, StatusRule.created_at))).all()
    names = await _names(db, rules)
    return [_out(r, names) for r in rules]


@router.post("", response_model=StatusRuleOut, status_code=201)
async def create_rule(
    body: StatusRuleIn, db: DbSession,
    actor: AuthContext = require_permission("status_rules", "add"),
) -> dict:
    await _validate(db, body)
    conditions, actions = _children(body)
    rule = StatusRule(
        name=body.name, description=body.description,
        trigger_status=body.trigger_status,
        trigger_match_type=body.trigger_match_type,
        priority=body.priority, enabled=body.enabled,
        created_by=actor.person.id,
        conditions=conditions, actions=actions)
    db.add(rule)
    await db.flush()
    audit(db, actor_id=actor.person.id, entity_type="status_rule",
          entity_id=str(rule.id), action="create",
          changes=body.model_dump(mode="json"))
    await db.commit()
    invalidate_cache()
    return await _answer(db, await _get(db, rule.id))


@router.get("/schema")
async def rule_schema(
    db: DbSession,
    actor: AuthContext = require_permission("status_rules", "view"),
) -> dict:
    vocab = (await db.scalars(select(StatusValue).where(
        StatusValue.is_active.is_(True), StatusValue.record_type != "asset")
        .order_by(StatusValue.record_type, StatusValue.sort_order))).all()
    by_type: dict[str, list[dict]] = {}
    for v in vocab:
        by_type.setdefault(v.record_type, []).append(
            {"value": v.key, "label": v.label, "color": v.color})
    # one asset status list for the trigger, the two asset-status conditions and the two
    # set-asset-status actions: what the viewer is offered on any surface
    by_type["asset"] = [
        {"value": v.key, "label": v.label, "color": v.color}
        for v in await pickable_asset_statuses(db, "any", is_developer(actor))]
    sites = [{"value": str(sid), "label": name}
             for sid, name in (await db.execute(
                 select(Site.id, Site.name).order_by(natural(Site.name)))).all()]

    def options_for(source: str | None):
        if source is None:
            return None
        if source == "sites":
            return sites
        return by_type.get(source.removeprefix("status:"), [])

    return {
        "trigger_statuses": by_type["asset"],
        "match_types": by_type.get("processed_scan", []),
        "operators": [{"key": k, "label": k.replace("_", " "),
                       "needs_value": k not in ("is_null", "is_not_null")}
                      for k in OPERATORS],
        "condition_fields": [
            {"key": f.key, "label": f.label, "type": f.type, "nullable": f.nullable,
             **({"options": options_for(f.options_source)}
                if f.options_source else {})}
            for f in CONDITION_FIELDS.values()],
        "actions": [
            {"key": a.key, "label": a.label,
             "params": [
                 {"name": p.name, "type": p.type,
                  **({"options": list(p.options)} if p.options else {}),
                  **({"options": options_for(p.options_source)}
                     if p.options_source else {})}
                 for p in a.params]}
            for a in ACTIONS.values()],
        "sites": sites,
    }


@router.get("/executions", response_model=list[StatusRuleExecutionItem])
async def list_executions(
    db: DbSession,
    actor: AuthContext = require_permission("status_rules", "view"),
    rule_id: uuid.UUID | None = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> list[dict]:
    query = (select(StatusRuleExecution, ProcessedScan.scanned_value,
                    ProcessedScan.status)
             .outerjoin(ProcessedScan,
                        StatusRuleExecution.processed_scan_id
                        == ProcessedScan.id)
             .order_by(StatusRuleExecution.executed_at.desc(),
                       StatusRuleExecution.id.desc())
             .limit(limit).offset(offset))
    if rule_id is not None:
        query = query.where(StatusRuleExecution.rule_id == rule_id)
    rows = (await db.execute(query)).all()
    return [{
        "id": ex.id, "rule_id": ex.rule_id, "rule_name": ex.rule_name,
        "processed_scan_id": ex.processed_scan_id,
        "conditions_met": ex.conditions_met,
        **_split_match(ex.actions_applied), "error": ex.error,
        "executed_at": ex.executed_at, "duration_ms": ex.duration_ms,
        "scanned_value": value, "scan_status": status,
        "reprocess_job_id": ex.reprocess_job_id,
    } for ex, value, status in rows]


def _split_match(applied: list) -> dict:
    """The engine logs what the scan matched as a leading {"match": ...}
    entry; hand it back as its own field. Executions logged before that
    have none (match None)."""
    match = next((e["match"] for e in applied
                  if isinstance(e, dict) and "match" in e), None)
    return {"match": match,
            "actions_applied": [e for e in applied
                                if not (isinstance(e, dict) and "match" in e)]}


@router.get("/executions/stats", response_model=list[StatusRuleExecStat])
async def execution_stats(
    db: DbSession,
    actor: AuthContext = require_permission("status_rules", "view"),
) -> list[dict]:
    rows = (await db.execute(
        select(StatusRuleExecution.rule_id,
               func.count().label("run_count"),
               func.count().filter(
                   StatusRuleExecution.conditions_met).label("met_count"),
               func.max(StatusRuleExecution.executed_at),
               func.avg(StatusRuleExecution.duration_ms))
        .where(StatusRuleExecution.rule_id.is_not(None))
        .group_by(StatusRuleExecution.rule_id))).all()
    return [{"rule_id": r[0], "run_count": r[1], "met_count": r[2],
             "last_run_at": r[3],
             "avg_duration_ms": float(r[4]) if r[4] is not None else None}
            for r in rows]


@router.get("/{rule_id}", response_model=StatusRuleOut)
async def get_rule(
    rule_id: uuid.UUID, db: DbSession,
    actor: AuthContext = require_permission("status_rules", "view"),
) -> dict:
    return await _answer(db, await _get(db, rule_id))


@router.put("/{rule_id}", response_model=StatusRuleOut)
async def replace_rule(
    rule_id: uuid.UUID, body: StatusRuleIn, db: DbSession,
    actor: AuthContext = require_permission("status_rules", "change"),
) -> dict:
    rule = await _get(db, rule_id)
    await _validate(db, body)
    rule.name = body.name
    rule.description = body.description
    rule.trigger_status = body.trigger_status
    rule.trigger_match_type = body.trigger_match_type
    rule.priority = body.priority
    rule.enabled = body.enabled
    conditions, actions = _children(body)
    rule.conditions[:] = conditions      # delete-orphan replaces children
    rule.actions[:] = actions
    rule.updated_at = datetime.now(UTC)
    audit(db, actor_id=actor.person.id, entity_type="status_rule",
          entity_id=str(rule.id), action="update",
          changes=body.model_dump(mode="json"))
    await db.commit()
    invalidate_cache()
    return await _answer(db, await _get(db, rule.id))


@router.patch("/{rule_id}", response_model=StatusRuleOut)
async def toggle_rule(
    rule_id: uuid.UUID, body: StatusRulePatch, db: DbSession,
    actor: AuthContext = require_permission("status_rules", "change"),
) -> dict:
    rule = await _get(db, rule_id)
    rule.enabled = body.enabled
    rule.updated_at = datetime.now(UTC)
    audit(db, actor_id=actor.person.id, entity_type="status_rule",
          entity_id=str(rule.id), action="toggle",
          changes={"enabled": body.enabled})
    await db.commit()
    invalidate_cache()
    return await _answer(db, await _get(db, rule.id))


@router.delete("/{rule_id}", status_code=204)
async def delete_rule(
    rule_id: uuid.UUID, db: DbSession,
    actor: AuthContext = require_permission("status_rules", "delete"),
) -> None:
    rule = await _get(db, rule_id)
    audit(db, actor_id=actor.person.id, entity_type="status_rule",
          entity_id=str(rule.id), action="delete",
          changes={"name": rule.name})
    await db.delete(rule)
    await db.commit()
    invalidate_cache()
