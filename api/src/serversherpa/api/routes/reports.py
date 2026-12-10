"""Reports: definitions (the Available tab) and runs (History + the
Generate modal). Reads gate on reports:view; clone/generate and the
notify toggle on reports:add; edit on reports:change; delete on
reports:delete."""

import uuid
from datetime import UTC, date, datetime

from fastapi import APIRouter, HTTPException, Query, Response
from sqlalchemy import or_, select

from serversherpa.access.scope import scope_conditions
from serversherpa.api.deps import AuthContext, DbSession, require_permission
from serversherpa.api.schemas import (
    ReportDefinitionOut, ReportDefinitionUpdateIn, ReportDownloadOut,
    ReportRunCreateIn, ReportRunNotifyIn, ReportRunOut, ScanHistoryPreviewInitiativeOut,
    ScanHistoryPreviewOut, ScanHistoryPreviewStatusOut, SurveyPartnerOut,
    TimesheetPreviewOut,
)
from serversherpa.config import learning_on
from serversherpa.db.models import (
    Initiative, Partner, Person, ReportDefinition, ReportRun,
)
from serversherpa.db.ordering import natural
from serversherpa.learning.access import is_manager
from serversherpa.plans.service import plan_of_initiative
from serversherpa.reports import learning_compliance as learning_report
from serversherpa.reports import project_plan as plan_report
from serversherpa.reports import timesheet as timesheet_report
from serversherpa.reports.move_scan_history.gather import gather as gather_scan_history
from serversherpa.reports.registry import OptionsError, get_module
from serversherpa.services.audit import audit, diff, snapshot
from serversherpa.services.storage import presign_get
from serversherpa.status.availability import is_developer

router = APIRouter(prefix="/reports", tags=["reports"])

DEFINITION_FIELDS = ["name", "description", "options"]


def _err(status: int, code: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, **extra})


async def _definition(db: DbSession, definition_id: uuid.UUID) -> ReportDefinition:
    d = await db.get(ReportDefinition, definition_id)
    if d is None or d.archived_at is not None:
        raise _err(404, "definition_not_found")
    if d.report_type == learning_report.report_type and not learning_on():
        # with Learning off its report is an unknown definition everywhere
        raise _err(404, "definition_not_found")
    return d


async def _name_taken(db: DbSession, name: str, *, exclude: uuid.UUID | None) -> bool:
    q = select(ReportDefinition.id).where(ReportDefinition.name == name,
                                          ReportDefinition.archived_at.is_(None))
    if exclude is not None:
        q = q.where(ReportDefinition.id != exclude)
    return (await db.scalar(q)) is not None


def _validated_options(report_type: str, options: dict, *, run: bool = False) -> dict:
    """Definition PATCHes always shape-check via the module's
    `validate_options`; queuing a run (`run=True`) uses `validate_run_options`
    when the module has one (only Site & Move Survey does today — it's the
    only type with run-only keys, `partner_id` chief among them), falling
    back to `validate_options` for every other type so this stays a no-op
    for Move Report."""
    module = get_module(report_type)
    validator = (getattr(module, "validate_run_options", None) or module.validate_options
                if run else module.validate_options)
    try:
        return validator(options)
    except OptionsError as exc:
        raise _err(422, "invalid_options", problems=exc.problems) from None


@router.get("/definitions", response_model=list[ReportDefinitionOut])
async def list_definitions(
    db: DbSession, _actor: AuthContext = require_permission("reports", "view"),
) -> list[ReportDefinitionOut]:
    q = select(ReportDefinition).where(ReportDefinition.archived_at.is_(None))
    if not learning_on():
        q = q.where(ReportDefinition.report_type != learning_report.report_type)
    rows = await db.scalars(
        q.order_by(ReportDefinition.is_system.desc(), natural(ReportDefinition.name)))
    return list(rows)


@router.post("/definitions/{definition_id}/clone", response_model=ReportDefinitionOut,
             status_code=201)
async def clone_definition(
    definition_id: uuid.UUID, db: DbSession,
    actor: AuthContext = require_permission("reports", "add"),
) -> ReportDefinitionOut:
    src = await _definition(db, definition_id)
    name = f"{src.name} (copy)"
    n = 2
    while await _name_taken(db, name, exclude=None):
        name = f"{src.name} (copy {n})"
        n += 1
    d = ReportDefinition(name=name, description=src.description,
                         report_type=src.report_type, options=dict(src.options),
                         is_system=False, created_by=actor.person.id)
    db.add(d)
    await db.flush()
    audit(db, actor_id=actor.person.id, entity_type="report_definition",
          entity_id=str(d.id), action="clone",
          changes={"source_id": {"from": None, "to": str(src.id)},
                   "name": {"from": None, "to": name}})
    await db.commit()
    await db.refresh(d)
    return d


@router.patch("/definitions/{definition_id}", response_model=ReportDefinitionOut)
async def update_definition(
    definition_id: uuid.UUID, body: ReportDefinitionUpdateIn, db: DbSession,
    actor: AuthContext = require_permission("reports", "change"),
) -> ReportDefinitionOut:
    d = await _definition(db, definition_id)
    before = snapshot(d, DEFINITION_FIELDS)
    patch = body.model_dump(exclude_unset=True)
    if "name" in patch:
        patch["name"] = patch["name"].strip()
        if not patch["name"]:            # min_length=1 passes "   "; strip must not
            raise _err(422, "invalid_options", problems=["name is required"])
        # System definitions (Site & Move Survey, Move Report, Move Scan
        # History) legitimately take option/description edits from the
        # portal — the security concern is renaming/repointing one, not
        # editing its options. So the identity check is narrow: only a
        # *changed* name on a system row 409s; the same name (a no-op
        # resubmit) and options/description edits stay allowed.
        if d.is_system and patch["name"] != d.name:
            raise _err(409, "system_definition")
        if await _name_taken(db, patch["name"], exclude=d.id):
            raise _err(409, "name_in_use")
    if "options" in patch:
        patch["options"] = _validated_options(d.report_type, patch["options"])
    for k, v in patch.items():
        setattr(d, k, v)
    d.updated_at = datetime.now(UTC)
    changes = diff(before, snapshot(d, DEFINITION_FIELDS))
    if changes:
        audit(db, actor_id=actor.person.id, entity_type="report_definition",
              entity_id=str(d.id), action="update", changes=changes)
    await db.commit()
    await db.refresh(d)
    return d


@router.delete("/definitions/{definition_id}", status_code=204)
async def delete_definition(
    definition_id: uuid.UUID, db: DbSession,
    actor: AuthContext = require_permission("reports", "delete"),
) -> Response:
    d = await _definition(db, definition_id)
    if d.is_system:
        raise _err(409, "system_definition")
    d.archived_at = datetime.now(UTC)
    audit(db, actor_id=actor.person.id, entity_type="report_definition",
          entity_id=str(d.id), action="delete",
          changes={"name": {"from": d.name, "to": None}})
    await db.commit()
    return Response(status_code=204)


# ── runs ───────────────────────────────────────────────────────────

RUNS_DEFAULT_LIMIT = 100
RUNS_MAX_LIMIT = 500


def _run_out(run: ReportRun, definition_name: str, initiative_name: str | None,
             preferred: str | None, first: str, last: str) -> ReportRunOut:
    return ReportRunOut(
        id=run.id, definition_id=run.definition_id, definition_name=definition_name,
        report_type=run.report_type, initiative_id=run.initiative_id,
        initiative_name=initiative_name or "—", options=run.options, status=run.status,
        error=run.error, requested_by=run.requested_by,
        requested_by_name=f"{preferred or first} {last}".strip(),
        requested_rank=run.requested_rank,
        notify=run.notify, filename=run.filename, size_bytes=run.size_bytes,
        started_at=run.started_at, finished_at=run.finished_at, created_at=run.created_at)


def _visible_runs(actor: AuthContext):
    """The history gate as a SQL predicate: own runs always; otherwise only
    runs requested at or below the actor's rank; and the initiative must be
    in the actor's scope."""
    q = (select(ReportRun, ReportDefinition.name, Initiative.name,
                Person.preferred_name, Person.first_name, Person.last_name)
         .join(ReportDefinition, ReportDefinition.id == ReportRun.definition_id)
         # outer: a run's initiative_id may be null (Site & Move Survey with
         # no initiative) — an inner join would drop those rows from history
         .outerjoin(Initiative, Initiative.id == ReportRun.initiative_id)
         .join(Person, Person.id == ReportRun.requested_by)
         .where(or_(ReportRun.requested_by == actor.person.id,
                    ReportRun.requested_rank <= actor.access.max_rank)))
    # Defence in depth: `reports` is a global-only resource today, so
    # scope_conditions() always returns None here and this leg is
    # unreachable. It stays so that the day initiatives grow a scoped
    # grant, history narrows with them instead of leaking.
    cond = scope_conditions("initiatives", actor.access, actor.person.id)
    if cond is not None:
        q = q.where(cond)
    if not actor.access.can("time", "view"):
        # hours are time data: a timesheet run is invisible (list, get,
        # download) to anyone who can't see the Timesheet screen
        q = q.where(ReportRun.report_type != timesheet_report.report_type)
    if not learning_on() or not is_manager(actor.access, "view"):
        # who has signed what is for learning managers, and with Learning
        # off its runs are seen by no one
        q = q.where(ReportRun.report_type != learning_report.report_type)
    if not actor.access.can("project_plans", "view"):
        # a plan's PDF is plan data, seen only by those who may open the plan
        q = q.where(ReportRun.report_type != plan_report.report_type)
    return q


async def _visible_run(db: DbSession, run_id: uuid.UUID, actor: AuthContext) -> ReportRunOut:
    row = (await db.execute(_visible_runs(actor).where(ReportRun.id == run_id))).first()
    if row is None:
        raise _err(404, "run_not_found")
    return _run_out(*row)


def _learning_initiative(report_type: str, body: ReportRunCreateIn) -> uuid.UUID | None:
    """The Learning compliance run's initiative: the request's, or the
    `initiative_id` option when the request has none. Both given must agree
    (the run's column is the source of truth, so it can't contradict its
    options)."""
    options = _validated_options(report_type, body.options, run=True)
    from_options = uuid.UUID(options["initiative_id"]) if "initiative_id" in options else None
    if (body.initiative_id is not None and from_options is not None
            and body.initiative_id != from_options):
        raise _err(422, "invalid_options",
                   problems=["option 'initiative_id' disagrees with the run's initiative"])
    return body.initiative_id or from_options


@router.post("/runs", response_model=ReportRunOut, status_code=201)
async def create_run(
    body: ReportRunCreateIn, db: DbSession,
    actor: AuthContext = require_permission("reports", "add"),
) -> ReportRunOut:
    d = await _definition(db, body.definition_id)
    if d.report_type == timesheet_report.report_type and not actor.access.can("time", "view"):
        raise _err(403, "time_view_required")
    if (d.report_type == plan_report.report_type
            and not actor.access.can("project_plans", "view")):
        raise _err(403, "project_plans_view_required")
    initiative_id = body.initiative_id
    if d.report_type == learning_report.report_type:
        if not is_manager(actor.access, "view"):
            raise _err(403, "learning_view_required")
        initiative_id = _learning_initiative(d.report_type, body)
    ini: Initiative | None = None
    if initiative_id is None:
        # Site & Move Survey (partner + manually chosen sites), the
        # Timesheet (the job is an optional filter) and Learning compliance
        # (no initiative = everyone) can run with no initiative at all —
        # every other type still needs one to report on.
        if d.report_type not in ("site_move_survey", timesheet_report.report_type,
                                 learning_report.report_type):
            raise _err(422, "initiative_required")
    else:
        ini = await db.get(Initiative, initiative_id)
        cond = scope_conditions("initiatives", actor.access, actor.person.id)
        if ini is None or ini.archived_at is not None or (
                cond is not None and await db.scalar(
                    select(Initiative.id).where(Initiative.id == ini.id, cond)) is None):
            raise _err(404, "initiative_not_found")
        if d.report_type == plan_report.report_type:
            plan = await plan_of_initiative(db, ini.id)
            if plan is None:
                raise _err(404, "plan_not_found")
    options_input = body.options
    if d.report_type == "site_move_survey":
        # The definition's own saved options (company_name + the three
        # toggles) are the baseline for a run that never mentions them —
        # the Generate modal never sends company_name at all, and may not
        # send every toggle either. Merging here (rather than leaving it
        # to build()'s own belt-and-braces merge) matters because
        # validate_run_options's normalization fills in every missing
        # toggle/company_name key with this module's HARDCODED defaults;
        # once that's baked into the stored run.options, build() can no
        # longer tell "the caller didn't mention this key" from "the
        # caller explicitly chose the default", and the definition's real
        # value is lost. Run keys still win over the definition's when
        # actually present in the request.
        options_input = {**(d.options or {}), **body.options}
    options = _validated_options(d.report_type, options_input, run=True)
    if d.report_type == plan_report.report_type:
        # the range against the plan itself: days wholly outside it, or a
        # span over the PDF's bound (the build checks the same again)
        try:
            await plan_report.check_against_plan(db, plan, options)
        except OptionsError as exc:
            raise _err(422, "invalid_options", problems=exc.problems) from None
    run = ReportRun(definition_id=d.id, report_type=d.report_type,
                    initiative_id=ini.id if ini is not None else None,
                    options=options, requested_by=actor.person.id,
                    requested_rank=actor.access.max_rank, notify=body.notify)
    db.add(run)
    await db.flush()
    audit(db, actor_id=actor.person.id, entity_type="report_run", entity_id=str(run.id),
          action="create", changes={"definition": {"from": None, "to": d.name},
                                    "initiative_id": {
                                        "from": None,
                                        "to": str(ini.id) if ini is not None else None}})
    await db.commit()
    return await _visible_run(db, run.id, actor)


@router.get("/site-move-survey/partners", response_model=list[SurveyPartnerOut])
async def list_survey_partners(
    db: DbSession, _actor: AuthContext = require_permission("reports", "view"),
) -> list[SurveyPartnerOut]:
    """Logistics partners the Generate modal's Partner step can choose.
    The xlsx template itself is a `survey_template` attachment on the
    report definition (not the partner — templates are company-owned),
    so this returns just id/name; the modal shows a "no template on
    this report" notice off the definition's own Files, not per-row."""
    rows = (await db.execute(
        select(Partner.id, Partner.name)
        .where(Partner.archived_at.is_(None), Partner.partner_types.any("logistics"))
        .order_by(natural(Partner.name)))).all()
    return [SurveyPartnerOut(id=pid, name=name) for pid, name in rows]


@router.get("/move-scan-history/preview", response_model=ScanHistoryPreviewOut)
async def move_scan_history_preview(
    initiative_id: uuid.UUID, db: DbSession,
    actor: AuthContext = require_permission("reports", "view"),
) -> ScanHistoryPreviewOut:
    """Feeds the Generate modal's options step: KPI tiles and the status
    chip strip, computed by the same `gather()` the run itself uses, so
    the preview and the eventual report never disagree. Scope check is
    identical to `create_run`'s — an archived or out-of-scope initiative
    404s the same way."""
    ini = await db.get(Initiative, initiative_id)
    cond = scope_conditions("initiatives", actor.access, actor.person.id)
    if ini is None or ini.archived_at is not None or (
            cond is not None and await db.scalar(
                select(Initiative.id).where(Initiative.id == ini.id, cond)) is None):
        raise _err(404, "initiative_not_found")
    data = await gather_scan_history(db, initiative_id, developer=is_developer(actor))
    return ScanHistoryPreviewOut(
        initiative=ScanHistoryPreviewInitiativeOut(
            id=data.initiative_id, name=data.name, client_name=data.client_name,
            scheduled_start=data.scheduled_start, source_name=data.source_name,
            destination_name=data.destination_name),
        total_assets=data.total_assets, scanned_assets=data.scanned_assets,
        completed=data.completed, completion_pct=data.completion_pct,
        last_scan_at=data.last_scan_at,
        statuses=[ScanHistoryPreviewStatusOut(
            key=s.key, label=s.label, color=s.color, in_pipeline=s.in_pipeline,
            scan_count=s.scan_count) for s in data.statuses])


@router.get("/timesheet/preview", response_model=TimesheetPreviewOut)
async def timesheet_preview(
    db: DbSession,
    from_day: str | None = Query(None, alias="from"),
    to_day: str | None = Query(None, alias="to"),
    person_id: str | None = None, initiative_id: uuid.UUID | None = None,
    site_id: str | None = None, statuses: str | None = None,
    format: str | None = None,
    actor: AuthContext = require_permission("reports", "view"),
) -> TimesheetPreviewOut:
    """Feeds the Generate modal's KPI tiles from the same gather the run
    uses. Needs time:view on top of reports:view; validates exactly like a
    run (422 `bad_options`); an oversized range answers `too_many` instead
    of failing; `format` (`xlsx` default, `pdf`) picks which limit applies."""
    if not actor.access.can("time", "view"):
        raise _err(403, "time_view_required")
    raw: dict = {"from": from_day, "to": to_day, "person_id": person_id, "site_id": site_id}
    if statuses is not None:
        raw["statuses"] = [s.strip() for s in statuses.split(",") if s.strip()]
    if format is not None:
        raw["format"] = format
    try:
        options = timesheet_report.validate_run_options(raw)
    except OptionsError as exc:
        raise _err(422, "bad_options", problems=exc.problems) from None
    if initiative_id is not None:
        ini = await db.get(Initiative, initiative_id)
        cond = scope_conditions("initiatives", actor.access, actor.person.id)
        if ini is None or ini.archived_at is not None or (
                cond is not None and await db.scalar(
                    select(Initiative.id).where(Initiative.id == ini.id, cond)) is None):
            raise _err(404, "initiative_not_found")
    filters = timesheet_report.gather.TimesheetFilters(
        from_day=date.fromisoformat(options["from"]), to_day=date.fromisoformat(options["to"]),
        person_id=uuid.UUID(options["person_id"]) if "person_id" in options else None,
        initiative_id=initiative_id,
        site_id=uuid.UUID(options["site_id"]) if "site_id" in options else None,
        statuses=tuple(options.get("statuses") or
                       timesheet_report.default_options()["default_statuses"]))
    try:
        data = await timesheet_report.gather.gather(
            db, filters, fmt=options.get("format", "xlsx"))
    except timesheet_report.gather.TimesheetTooLarge:
        return TimesheetPreviewOut(entries=0, people=0, days=0, approved_minutes=0,
                                   pending_minutes=0, flagged_entries=0, too_many=True)
    return TimesheetPreviewOut(
        entries=len(data.entries), people=data.people, days=data.day_count,
        approved_minutes=data.approved_minutes, pending_minutes=data.pending_minutes,
        flagged_entries=data.flagged_entries, too_many=False)


@router.get("/runs", response_model=list[ReportRunOut])
async def list_runs(
    db: DbSession, status: str | None = None, report_type: str | None = None,
    initiative_id: uuid.UUID | None = None, before: datetime | None = None,
    limit: int = RUNS_DEFAULT_LIMIT,
    actor: AuthContext = require_permission("reports", "view"),
) -> list[ReportRunOut]:
    q = _visible_runs(actor)
    if status is not None:
        q = q.where(ReportRun.status == status)
    if report_type is not None:
        q = q.where(ReportRun.report_type == report_type)
    if initiative_id is not None:
        q = q.where(ReportRun.initiative_id == initiative_id)
    if before is not None:
        q = q.where(ReportRun.created_at < before)
    q = (q.order_by(ReportRun.created_at.desc(), ReportRun.id.desc())
          .limit(max(1, min(limit, RUNS_MAX_LIMIT))))
    return [_run_out(*row) for row in (await db.execute(q)).all()]


@router.get("/runs/{run_id}", response_model=ReportRunOut)
async def get_run(
    run_id: uuid.UUID, db: DbSession,
    actor: AuthContext = require_permission("reports", "view"),
) -> ReportRunOut:
    return await _visible_run(db, run_id, actor)


@router.get("/runs/{run_id}/download", response_model=ReportDownloadOut)
async def download_run(
    run_id: uuid.UUID, db: DbSession,
    actor: AuthContext = require_permission("reports", "view"),
) -> ReportDownloadOut:
    out = await _visible_run(db, run_id, actor)
    run = await db.get(ReportRun, run_id)
    if out.status != "completed" or not run.storage_key:
        raise _err(409, "not_ready")
    url = presign_get(run.storage_key, download_filename=run.filename)
    assert url is not None
    return ReportDownloadOut(url=url)


@router.patch("/runs/{run_id}", response_model=ReportRunOut)
async def set_run_notify(
    run_id: uuid.UUID, body: ReportRunNotifyIn, db: DbSession,
    actor: AuthContext = require_permission("reports", "add"),
) -> ReportRunOut:
    await _visible_run(db, run_id, actor)
    run = await db.get(ReportRun, run_id)
    if run.requested_by != actor.person.id:
        raise _err(403, "forbidden")
    run.notify = body.notify
    await db.commit()
    return await _visible_run(db, run_id, actor)
