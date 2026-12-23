"""Trucks — logistics truckloads on a move (V2 parity). Internal-only
resource; all actors are globally anchored (mirrors containers.py)."""

import asyncio
import json
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Query, Request, Response
from sqlalchemy import Row, delete, func, select, true
from starlette.exceptions import HTTPException as StarletteHTTPException

from serversherpa.api.bulk_routes import bulk_http_error, require_bulk_rank, rows_from_request
from serversherpa.api.deps import AuthContext, DbSession, require_permission
from serversherpa.api.schemas import (
    MacroPointApplyOut, MacroPointPreviewOut, TruckContainerOut, TruckCreateIn, TruckDetail, TruckEndSite,
    TruckEventOut, TruckFeedPage,
    TruckItem, TruckLastUpdate, TruckMapPoint, TruckSummary, TruckTrailPoint,
    TruckUpdateCreateIn, TruckUpdateIn, TruckUpdateOut,
)
from serversherpa.db.models import (
    Container, ContainerAsset, Initiative, Site, StatusValue, Truck,
    TruckContainer, TruckEvent, TruckUpdate,
)
from serversherpa.db.ordering import natural
from serversherpa.notifications.status_changes import announce_truck_status_changed
from serversherpa.services.audit import audit, diff, snapshot
from serversherpa.trucks import bulk_import as bulk
from serversherpa.trucks.bulk_create import TRUCK_FIELDS
from serversherpa.trucks.crates import (
    audit_taken_off, may_move_crates, put_on_truck, set_crates,
)
from serversherpa.trucks.feed import FeedCursorError, build_feed
from serversherpa.trucks.location import LocationError, format_location, parse_location
from serversherpa.trucks.macropoint import apply as mp
from serversherpa.trucks.trip import apply_status_change, start_trip_if_needed

router = APIRouter(prefix="/trucks", tags=["trucks"])

NON_NULLABLE_FIELDS = ("name", "status", "contact_info", "team_drive", "tracking_type")

# Newest trail points kept per truck on /trucks/map (returned oldest -> newest).
TRAIL_POINT_CAP = 500
# Statuses the summary counts and whose containers count as "on board".
SUMMARY_STATUSES = ("in_transit", "active", "at_destination")


def _err(status: int, code: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, **extra})


async def _get_truck(db: DbSession, truck_id: uuid.UUID) -> Truck:
    truck = await db.get(Truck, truck_id)
    if truck is None:
        raise _err(404, "truck_not_found")
    return truck


async def _vocab(db: DbSession) -> tuple[dict, dict]:
    rows = (await db.scalars(select(StatusValue).where(
        StatusValue.record_type.in_(("truck", "container"))))).all()
    statuses = {s.key: (s.label, s.color)
                for s in rows if s.record_type == "truck"}
    container_statuses = {s.key: (s.label, s.color)
                          for s in rows if s.record_type == "container"}
    return statuses, container_statuses


async def _truck_statuses(db: DbSession) -> dict:
    statuses, _ = await _vocab(db)
    return statuses


async def _latest_updates(db: DbSession, ids: list[uuid.UUID]) -> dict[uuid.UUID, Row]:
    """Each listed truck's newest update, one statement: a LATERAL per truck
    takes the first row of `ix_truck_updates_truck_recorded`, so a truck's
    older history is never read (a DISTINCT ON over the table reads every
    update). Newest is (recorded_at, id), so ties are deterministic; it may
    carry no coordinates (lat/lng None). Trucks with no update are absent.
    Rows expose recorded_at, lat, lng, approximate_address."""
    if not ids:
        return {}
    newest = select(TruckUpdate.recorded_at, TruckUpdate.lat, TruckUpdate.lng,
                    TruckUpdate.approximate_address).where(TruckUpdate.truck_id == Truck.id)
    newest = (newest.order_by(TruckUpdate.recorded_at.desc(), TruckUpdate.id.desc())
              .limit(1).lateral("newest"))
    rows = (await db.execute(
        select(Truck.id, newest.c.recorded_at, newest.c.lat, newest.c.lng,
               newest.c.approximate_address)
        .select_from(Truck).join(newest, true())
        .where(Truck.id.in_(ids)))).all()
    return {r[0]: r for r in rows}


async def _context(db: DbSession, trucks: list[Truck]) -> tuple:
    statuses, container_statuses = await _vocab(db)

    initiative_ids = {t.initiative_id for t in trucks if t.initiative_id}
    initiatives = dict((await db.execute(
        select(Initiative.id, Initiative.name)
        .where(Initiative.id.in_(initiative_ids))
    )).all()) if initiative_ids else {}

    site_ids = ({t.start_site_id for t in trucks if t.start_site_id} |
                {t.end_site_id for t in trucks if t.end_site_id})
    sites = dict((await db.execute(
        select(Site.id, Site.name).where(Site.id.in_(site_ids))
    )).all()) if site_ids else {}

    ids = [t.id for t in trucks]
    counts = dict((await db.execute(
        select(TruckContainer.truck_id, func.count())
        .where(TruckContainer.truck_id.in_(ids))
        .group_by(TruckContainer.truck_id)
    )).all()) if ids else {}

    last_updates = await _latest_updates(db, ids)

    return statuses, container_statuses, initiatives, sites, counts, last_updates


def _item(t: Truck, statuses: dict, container_statuses: dict,
          initiatives: dict, sites: dict, counts: dict,
          last_updates: dict) -> dict:
    label, color = statuses.get(t.status, (t.status, "#51606f"))
    last = last_updates.get(t.id)
    last_update = None
    if last is not None:
        last_update = TruckLastUpdate(
            recorded_at=last.recorded_at, lat=last.lat, lng=last.lng,
            approximate_address=last.approximate_address)
    return {
        "id": t.id, "legacy_id": t.legacy_id, "name": t.name,
        "driver_name": t.driver_name, "co_driver_name": t.co_driver_name,
        "team_drive": t.team_drive, "contact_info": t.contact_info,
        "status": t.status, "status_label": label, "status_color": color,
        "load_number": t.load_number, "seal_id": t.seal_id,
        "tracking_type": t.tracking_type,
        "initiative_id": t.initiative_id,
        "initiative_name": initiatives.get(t.initiative_id),
        "start_site_id": t.start_site_id,
        "start_site_name": sites.get(t.start_site_id),
        "end_site_id": t.end_site_id,
        "end_site_name": sites.get(t.end_site_id),
        "container_count": counts.get(t.id, 0),
        "last_update": last_update,
        "archived_at": t.archived_at, "created_at": t.created_at,
        "updated_at": t.updated_at,
    }


async def _truck_containers(db: DbSession, truck_id: uuid.UUID,
                            container_statuses: dict) -> list[TruckContainerOut]:
    rows = list((await db.scalars(
        select(Container).join(
            TruckContainer, TruckContainer.container_id == Container.id)
        .where(TruckContainer.truck_id == truck_id)
        .order_by(natural(Container.name)))))
    ids = [c.id for c in rows]
    asset_counts = dict((await db.execute(
        select(ContainerAsset.container_id, func.count())
        .where(ContainerAsset.container_id.in_(ids))
        .group_by(ContainerAsset.container_id)
    )).all()) if ids else {}
    out = []
    for c in rows:
        label, color = container_statuses.get(c.status, (c.status, "#51606f"))
        out.append(TruckContainerOut(
            id=c.id, name=c.name, status=c.status,
            status_label=label, status_color=color,
            asset_count=asset_counts.get(c.id, 0)))
    return out


async def _detail(db: DbSession, truck: Truck) -> TruckDetail:
    ctx = await _context(db, [truck])
    item = _item(truck, *ctx)
    item["containers"] = await _truck_containers(db, truck.id, ctx[1])
    return TruckDetail(**item)


@router.get("", response_model=list[TruckItem])
async def list_trucks(
    db: DbSession,
    include_archived: bool = False,
    initiative_id: uuid.UUID | None = None,
    statuses: list[str] = Query(default=[]),
    actor: AuthContext = require_permission("trucks", "view"),
) -> list[TruckItem]:
    """All trucks, newest first; optionally one move's and/or only the given
    statuses (repeated or comma-separated, like /trucks/map)."""
    query = select(Truck).order_by(Truck.created_at.desc())
    if not include_archived:
        query = query.where(Truck.archived_at.is_(None))
    if initiative_id is not None:
        query = query.where(Truck.initiative_id == initiative_id)
    wanted = _split_statuses(statuses)
    if wanted:
        query = query.where(Truck.status.in_(wanted))
    trucks = list(await db.scalars(query))
    ctx = await _context(db, trucks)
    return [TruckItem(**_item(t, *ctx)) for t in trucks]


# ── map ────────────────────────────────────────────────────────────
# Declared ABOVE get_truck: /trucks/map must never be swallowed by
# GET /trucks/{truck_id} (which would 422 on the non-UUID segment).

def _split_statuses(raw: list[str]) -> list[str]:
    """`statuses` may repeat (?statuses=a&statuses=b) or be comma-separated."""
    return [p for item in raw for p in (x.strip() for x in item.split(",")) if p]


async def _trails(db: DbSession, ids: list[uuid.UUID],
                  trip_only: bool) -> dict[uuid.UUID, list[TruckTrailPoint]]:
    """Every listed truck's newest TRAIL_POINT_CAP located points in ONE
    statement: a LATERAL per truck walks `ix_truck_updates_truck_recorded`
    newest-first and stops at the cap, so a truck's older history is never
    read. Newest is ranked by (recorded_at, id) so ties are deterministic;
    points come back oldest -> newest. With `trip_only`, only points since
    the truck's `trip_started_at` (all of them when it is NULL)."""
    if not ids:
        return {}
    newest = (select(TruckUpdate.id, TruckUpdate.recorded_at,
                     TruckUpdate.lat, TruckUpdate.lng)
              .where(TruckUpdate.truck_id == Truck.id,
                     TruckUpdate.lat.isnot(None), TruckUpdate.lng.isnot(None)))
    if trip_only:
        newest = newest.where(
            Truck.trip_started_at.is_(None)
            | (TruckUpdate.recorded_at >= Truck.trip_started_at))
    newest = (newest.order_by(TruckUpdate.recorded_at.desc(), TruckUpdate.id.desc())
              .limit(TRAIL_POINT_CAP).lateral("pts"))
    rows = (await db.execute(
        select(Truck.id, newest.c.recorded_at, newest.c.lat, newest.c.lng)
        .select_from(Truck).join(newest, true())
        .where(Truck.id.in_(ids))
        .order_by(Truck.id, newest.c.recorded_at, newest.c.id))).all()
    out: dict[uuid.UUID, list[TruckTrailPoint]] = {}
    for truck_id, at, lat, lng in rows:
        out.setdefault(truck_id, []).append(
            TruckTrailPoint(recorded_at=at, lat=lat, lng=lng))
    return out


@router.get("/map", response_model=list[TruckMapPoint])
async def trucks_map(
    db: DbSession, trails: bool = False, trip: bool = False,
    initiative_id: uuid.UUID | None = None,
    statuses: list[str] = Query(default=[]),
    actor: AuthContext = require_permission("trucks", "view"),
) -> list[TruckMapPoint]:
    # Trucks are chosen first (cheap filters), then each one's newest located
    # update is read by a LATERAL on the (truck_id, recorded_at DESC) index;
    # only trucks with a located update appear.
    latest = (select(TruckUpdate.recorded_at, TruckUpdate.lat, TruckUpdate.lng,
                     TruckUpdate.approximate_address)
              .where(TruckUpdate.truck_id == Truck.id,
                     TruckUpdate.lat.isnot(None), TruckUpdate.lng.isnot(None))
              .order_by(TruckUpdate.recorded_at.desc(), TruckUpdate.id.desc())
              .limit(1).lateral("latest"))
    query = (select(Truck, latest.c.recorded_at, latest.c.lat, latest.c.lng,
                    latest.c.approximate_address,
                    Site.name, Site.latitude, Site.longitude)
             .select_from(Truck).join(latest, true())
             .outerjoin(Site, Site.id == Truck.end_site_id)
             .where(Truck.archived_at.is_(None)))
    wanted = _split_statuses(statuses)
    if wanted:
        query = query.where(Truck.status.in_(wanted))
    else:
        query = query.where(Truck.status != "historical")
    if initiative_id is not None:
        query = query.where(Truck.initiative_id == initiative_id)
    rows = (await db.execute(query.order_by(natural(Truck.name)))).all()
    statuses_vocab = await _truck_statuses(db)
    # trip=true implies trails: the dashboard asks for nothing else
    trail_by_truck = (await _trails(db, [r[0].id for r in rows], trip_only=trip)
                      if trails or trip else {})
    out = []
    for t, at, lat, lng, addr, end_name, end_lat, end_lng in rows:
        label, color = statuses_vocab.get(t.status, (t.status, "#51606f"))
        end_site = (TruckEndSite(name=end_name, latitude=end_lat, longitude=end_lng)
                    if end_name is not None and end_lat is not None
                    and end_lng is not None else None)
        out.append(TruckMapPoint(
            id=t.id, name=t.name, status=t.status, status_label=label,
            status_color=color, driver_name=t.driver_name,
            load_number=t.load_number, seal_id=t.seal_id,
            last_update=TruckLastUpdate(recorded_at=at, lat=lat, lng=lng,
                                        approximate_address=addr),
            trail=trail_by_truck.get(t.id, []), end_site=end_site))
    return out


@router.get("/summary", response_model=TruckSummary)
async def trucks_summary(
    db: DbSession, initiative_id: uuid.UUID | None = None,
    actor: AuthContext = require_permission("trucks", "view"),
) -> TruckSummary:
    """Headline counts for the Shipments dashboard (non-archived trucks)."""
    scope = [Truck.archived_at.is_(None)]
    if initiative_id is not None:
        scope.append(Truck.initiative_id == initiative_id)
    counts = dict((await db.execute(
        select(Truck.status, func.count()).where(*scope)
        .where(Truck.status.in_(SUMMARY_STATUSES)).group_by(Truck.status))).all())
    on_board = await db.scalar(
        select(func.count(func.distinct(TruckContainer.container_id)))
        .select_from(TruckContainer)
        .join(Truck, Truck.id == TruckContainer.truck_id)
        .where(*scope).where(Truck.status.in_(SUMMARY_STATUSES))) or 0
    return TruckSummary(
        in_transit=counts.get("in_transit", 0), active=counts.get("active", 0),
        at_destination=counts.get("at_destination", 0), containers_on_board=on_board)


@router.get("/feed", response_model=TruckFeedPage)
async def trucks_feed(
    db: DbSession, initiative_id: uuid.UUID | None = None,
    limit: int = Query(50, ge=1, le=200),
    before: str | None = Query(None, max_length=200),
    actor: AuthContext = require_permission("trucks", "view"),
) -> TruckFeedPage:
    """Shipment update feed, newest first. Pass `next_before` back verbatim
    as `before` for the next page (see trucks/feed.py for the cursor)."""
    try:
        page = await build_feed(db, limit=limit, before=before,
                                initiative_id=initiative_id)
    except FeedCursorError as exc:
        raise _err(422, "bad_cursor") from exc
    return TruckFeedPage(**page)


async def _macropoint_inputs(request: Request) -> tuple[list[tuple[str, bytes]], str, str | None]:
    """The multipart body of the MacroPoint routes: `files` (0..n .eml),
    `text` (pasted email text) and, for apply, `assignments` (JSON)."""
    if not request.headers.get("content-type", "").startswith("multipart/"):
        raise _err(422, "multipart_required")
    # Starlette parses the whole multipart body (files spool to temp disk)
    # before any size check below can run, so refuse an oversize body by its
    # declared length first. A chunked body has no length: require one.
    declared = request.headers.get("content-length")
    if declared is None or not (declared.isascii() and declared.isdigit()):
        raise _err(411, "length_required")
    if int(declared) > mp.MAX_TOTAL_BYTES + mp.MAX_TEXT_BYTES + 64 * 1024:
        raise _err(413, "upload_too_large", limit=mp.MAX_TOTAL_BYTES)
    try:
        form = await request.form(max_files=mp.MAX_FILES + 1, max_fields=10,
                                  max_part_size=mp.MAX_TEXT_BYTES + 1024)
    except StarletteHTTPException as exc:
        # Starlette's own limits: max_files is hit before our count check
        # when far more than MAX_FILES files arrive.
        if "files" in str(exc.detail).lower():
            raise _err(413, "too_many_files", limit=mp.MAX_FILES) from None
        raise _err(413, "upload_too_large") from None
    try:
        uploads = [u for u in form.getlist("files") if not isinstance(u, str)]
        if len(uploads) > mp.MAX_FILES:
            raise _err(413, "too_many_files", limit=mp.MAX_FILES)
        files: list[tuple[str, bytes]] = []
        total = 0
        for upload in uploads:
            data = await upload.read(mp.MAX_FILE_BYTES + 1)
            if len(data) > mp.MAX_FILE_BYTES:
                raise _err(413, "file_too_large", file=upload.filename,
                           limit=mp.MAX_FILE_BYTES)
            total += len(data)
            if total > mp.MAX_TOTAL_BYTES:
                raise _err(413, "upload_too_large", limit=mp.MAX_TOTAL_BYTES)
            files.append((upload.filename or "upload.eml", data))
        text = form.get("text") or ""
        if not isinstance(text, str):
            raise _err(422, "bad_text")
        if len(text.encode("utf-8")) > mp.MAX_TEXT_BYTES:
            raise _err(413, "text_too_large", limit=mp.MAX_TEXT_BYTES)
        if not files and not text.strip():
            raise _err(422, "nothing_to_parse")
        raw = form.get("assignments")
        return files, text, raw if isinstance(raw, str) else None
    finally:
        await form.close()


@router.post("/manual-update/macropoint/preview", response_model=MacroPointPreviewOut)
async def macropoint_preview(
    request: Request,
    db: DbSession,
    actor: AuthContext = require_permission("trucks", "change"),
) -> dict:
    """Parse MacroPoint emails and show what applying would do. Writes nothing."""
    files, text, _ = await _macropoint_inputs(request)
    return await mp.build_preview(db, files, text)


def _assignments(raw: str | None) -> dict[str, uuid.UUID | None]:
    try:
        data = json.loads(raw) if raw else {}
        if not isinstance(data, dict):
            raise ValueError
        return {str(k): (uuid.UUID(v) if v else None) for k, v in data.items()}
    except (ValueError, TypeError, AttributeError):
        raise _err(422, "bad_assignments") from None


@router.post("/manual-update/macropoint/apply", response_model=MacroPointApplyOut)
async def macropoint_apply(
    request: Request,
    db: DbSession,
    actor: AuthContext = require_permission("trucks", "change"),
) -> dict:
    """Apply MacroPoint emails: the same files/text as the preview plus
    `assignments` = {group_key: truck_id | null}. One transaction."""
    files, text, raw = await _macropoint_inputs(request)
    assignments = _assignments(raw)
    return await mp.apply_updates(db, actor.person.id, files, text, assignments)


# ── bulk import ────────────────────────────────────────────────────
# Declared ABOVE get_truck, like /map: /trucks/bulk-import/* must never be
# swallowed by GET /trucks/{truck_id}.

_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _attachment(filename: str) -> dict[str, str]:
    return {"Content-Disposition": f'attachment; filename="{filename}"'}


@router.get("/bulk-import/template")
async def bulk_import_template(
    db: DbSession,
    format: str = "csv",
    actor: AuthContext = require_permission("trucks", "add"),
):
    require_bulk_rank(actor)
    if format == "csv":
        return Response(bulk.build_template_csv(), media_type="text/csv",
                        headers=_attachment("trucks-template.csv"))
    if format == "xlsx":
        statuses, initiatives, sites = await bulk.reference_lists(db)
        return Response(bulk.build_template_xlsx(statuses, initiatives, sites),
                        media_type=_XLSX, headers=_attachment("trucks-template.xlsx"))
    raise _err(422, "unknown_format")


@router.get("/bulk-import/export")
async def bulk_import_export(
    db: DbSession,
    format: str = "xlsx",
    actor: AuthContext = require_permission("trucks", "add"),
):
    """The current trucks in the template's layout — fill in, re-upload."""
    require_bulk_rank(actor)
    if format not in ("csv", "xlsx"):
        raise _err(422, "unknown_format")
    rows = await bulk.export_rows(db)
    if format == "csv":
        return Response(bulk.build_rows_csv(rows), media_type="text/csv",
                        headers=_attachment("trucks-export.csv"))
    statuses, initiatives, sites = await bulk.reference_lists(db)
    content = await asyncio.to_thread(bulk.build_rows_xlsx, rows, statuses,
                                      initiatives, sites)
    return Response(content, media_type=_XLSX, headers=_attachment("trucks-export.xlsx"))


@router.post("/bulk-import/preview")
async def bulk_import_preview(
    request: Request,
    db: DbSession,
    actor: AuthContext = require_permission("trucks", "add"),
) -> dict:
    require_bulk_rank(actor)
    numbered = await rows_from_request(
        request, parse_upload=bulk.parse_upload, number_json_rows=bulk.number_json_rows)
    return await bulk.preview_rows(db, numbered, access=actor.access)


@router.post("/bulk-import/commit")
async def bulk_import_commit(
    request: Request,
    db: DbSession,
    actor: AuthContext = require_permission("trucks", "add"),
) -> dict:
    require_bulk_rank(actor)
    # updates go through here too, so the change permission is required as well
    if not actor.access.can("trucks", "change"):
        raise _err(403, "forbidden")
    try:
        body = await request.json()
    except ValueError:
        raise _err(422, "invalid_json") from None
    try:
        numbered = bulk.number_json_rows(body.get("rows"))
    except bulk.BulkImportError as exc:
        raise bulk_http_error(exc) from None
    approved = {str(s) for s in body.get("approved_updates") or []}
    try:
        return await bulk.commit_rows(
            db, actor.person.id, numbered, access=actor.access, approved_updates=approved,
            source_label=str(body.get("source") or "upload"))
    except bulk.BulkImportError as exc:
        raise bulk_http_error(exc) from None


@router.get("/{truck_id}", response_model=TruckDetail)
async def get_truck(
    truck_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("trucks", "view"),
) -> TruckDetail:
    return await _detail(db, await _get_truck(db, truck_id))


async def _check_refs(db: DbSession, data: dict) -> None:
    for field in ("start_site_id", "end_site_id"):
        if data.get(field) is not None and \
                await db.get(Site, data[field]) is None:
            raise _err(422, "site_not_found")
    if data.get("initiative_id") is not None and \
            await db.get(Initiative, data["initiative_id"]) is None:
        raise _err(422, "initiative_not_found")
    if data.get("status") is not None and await db.scalar(
        select(StatusValue).where(
            StatusValue.record_type == "truck",
            StatusValue.key == data["status"])) is None:
        raise _err(422, "unknown_status")
    container_ids = data.get("container_ids") or []
    if container_ids:
        found = set(await db.scalars(
            select(Container.id).where(Container.id.in_(container_ids))))
        if missing := [i for i in container_ids if i not in found]:
            raise _err(422, "container_not_found",
                      container_ids=[str(i) for i in missing])


@router.post("", response_model=TruckDetail, status_code=201)
async def create_truck(
    body: TruckCreateIn,
    db: DbSession,
    actor: AuthContext = require_permission("trucks", "add"),
) -> TruckDetail:
    """A crate that is on another truck moves to this one, which needs trucks:change as well:
    403 `crate_move_forbidden` without it, and nothing is saved."""
    data = body.model_dump(exclude={"container_ids"})
    data["name"] = (data.get("name") or "").strip()
    if not data["name"]:
        raise _err(422, "name_required")
    await _check_refs(db, {**data, "container_ids": body.container_ids})
    truck = Truck(**data, created_by=actor.person.id)
    start_trip_if_needed(truck)
    db.add(truck)
    await db.flush()
    moved = await put_on_truck(db, truck, body.container_ids)
    if moved and not may_move_crates(actor.access):
        raise _err(403, "crate_move_forbidden")     # uncommitted, so none of it is saved
    initial = snapshot(truck, TRUCK_FIELDS)
    changes = {field: {"from": None, "to": value}
               for field, value in initial.items()
               if value not in (None, "", {}, False)}
    audit(db, actor_id=actor.person.id, entity_type="truck",
          entity_id=str(truck.id), action="create", changes=changes)
    await audit_taken_off(db, actor.person.id, moved, via="portal")
    await db.commit()
    return await _detail(db, truck)


@router.patch("/{truck_id}", response_model=TruckDetail)
async def update_truck(
    truck_id: uuid.UUID,
    body: TruckUpdateIn,
    db: DbSession,
    actor: AuthContext = require_permission("trucks", "change"),
) -> TruckDetail:
    truck = await _get_truck(db, truck_id)
    data = body.model_dump(exclude_unset=True)
    for field in NON_NULLABLE_FIELDS:
        if field in data and data[field] is None:
            raise _err(422, f"{field}_required")
    container_ids = data.pop("container_ids", None)
    if "name" in data:
        data["name"] = (data["name"] or "").strip()
        if not data["name"]:
            raise _err(422, "name_required")
    await _check_refs(db, {**data, "container_ids": container_ids or []})

    had: set[uuid.UUID] = set()
    moved: dict[uuid.UUID, Truck] = {}
    if container_ids is not None:
        # before the truck's own fields: its crates are locked first (trucks/crates.py)
        had, moved = await set_crates(db, truck, container_ids)

    fields = list(data.keys())
    before = snapshot(truck, fields)
    for field, value in data.items():
        if field == "status":
            apply_status_change(truck, value)
        else:
            setattr(truck, field, value)
    changes = diff(before, snapshot(truck, fields))

    if container_ids is not None and set(container_ids) != had:
        changes["container_ids"] = {
            "from": [str(i) for i in had],
            "to": [str(i) for i in set(container_ids)]}

    if changes:
        truck.updated_at = datetime.now(UTC)
        audit(db, actor_id=actor.person.id, entity_type="truck",
              entity_id=str(truck_id), action="update", changes=changes)
        await audit_taken_off(db, actor.person.id, moved, via="portal")
        if "status" in changes:
            await announce_truck_status_changed(
                db, truck, old=changes["status"]["from"], new=changes["status"]["to"],
                actor_id=actor.person.id)
    await db.commit()
    return await _detail(db, truck)


@router.post("/{truck_id}/archive", status_code=204)
async def archive_truck(
    truck_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("trucks", "delete"),
) -> None:
    truck = await _get_truck(db, truck_id)
    truck.archived_at = datetime.now(UTC)
    truck.updated_at = truck.archived_at
    audit(db, actor_id=actor.person.id, entity_type="truck",
          entity_id=str(truck_id), action="archive")
    await db.commit()


@router.post("/{truck_id}/unarchive", status_code=204)
async def unarchive_truck(
    truck_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("trucks", "delete"),
) -> None:
    truck = await _get_truck(db, truck_id)
    truck.archived_at = None
    truck.updated_at = datetime.now(UTC)
    audit(db, actor_id=actor.person.id, entity_type="truck",
          entity_id=str(truck_id), action="restore")
    await db.commit()


def _update_out(u: TruckUpdate) -> TruckUpdateOut:
    return TruckUpdateOut(
        id=u.id, truck_id=u.truck_id, recorded_at=u.recorded_at,
        location=u.location, lat=u.lat, lng=u.lng,
        approximate_address=u.approximate_address, source=u.source)


@router.get("/{truck_id}/updates", response_model=list[TruckUpdateOut])
async def list_truck_updates(
    truck_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("trucks", "view"),
) -> list[TruckUpdateOut]:
    await _get_truck(db, truck_id)
    rows = await db.scalars(
        select(TruckUpdate).where(TruckUpdate.truck_id == truck_id)
        .order_by(TruckUpdate.recorded_at.desc()))
    return [_update_out(u) for u in rows]


@router.get("/{truck_id}/events", response_model=list[TruckEventOut])
async def list_truck_events(
    truck_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("trucks", "view"),
) -> list[TruckEventOut]:
    """Trip events (e.g. MacroPoint Arrived/Departed), newest first."""
    await _get_truck(db, truck_id)
    rows = await db.scalars(
        select(TruckEvent).where(TruckEvent.truck_id == truck_id)
        .order_by(TruckEvent.recorded_at.desc()))
    return [TruckEventOut.model_validate(e, from_attributes=True) for e in rows]


@router.post("/{truck_id}/updates", response_model=TruckUpdateOut, status_code=201)
async def create_truck_update(
    truck_id: uuid.UUID,
    body: TruckUpdateCreateIn,
    db: DbSession,
    actor: AuthContext = require_permission("trucks", "change"),
) -> TruckUpdateOut:
    await _get_truck(db, truck_id)
    try:
        lat, lng = parse_location(body.location)
    except LocationError as exc:
        raise _err(422, "invalid_location") from exc
    # Always store the canonical "lat, lng" text — a hand-typed "34.0007,-81"
    # and a tracker's {lat, lng} render identically in the updates table.
    location = format_location(lat, lng)
    update = TruckUpdate(
        truck_id=truck_id, recorded_at=body.recorded_at or datetime.now(UTC),
        location=location, lat=lat, lng=lng,
        approximate_address=body.approximate_address, source=body.source)
    db.add(update)
    await db.flush()
    audit(db, actor_id=actor.person.id, entity_type="truck",
          entity_id=str(truck_id), action="update_location",
          changes={"location": {"from": None, "to": location}})
    await db.commit()
    return _update_out(update)


@router.delete("/{truck_id}/updates", status_code=204)
async def clear_truck_updates(
    truck_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("trucks", "delete"),
) -> None:
    await _get_truck(db, truck_id)
    await db.execute(delete(TruckUpdate).where(TruckUpdate.truck_id == truck_id))
    await db.execute(delete(TruckEvent).where(TruckEvent.truck_id == truck_id))
    audit(db, actor_id=actor.person.id, entity_type="truck",
          entity_id=str(truck_id), action="clear_updates")
    await db.commit()
