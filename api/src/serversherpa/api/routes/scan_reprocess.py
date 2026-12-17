"""Developer › Reprocess scans: queue a replay of one move's last 24 hours of
device scans (dry run or Apply) and read the jobs back. The scan worker runs
the jobs; these routes only create and read rows. Under the `devtools`
resource like the rest of the Developer area."""

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException
from sqlalchemy import func, select

from serversherpa.api.deps import AuthContext, DbSession, require_permission
from serversherpa.api.schemas import (
    ScanReprocessIn, ScanReprocessJobOut, ScanReprocessMoveOut,
)
from serversherpa.db.models import Initiative, Person, ProcessedScan, ScanReprocessJob
from serversherpa.scans.reprocess import WINDOW, eligible_scans_query

router = APIRouter(prefix="/devtools/scan-reprocess", tags=["devtools"])

# module-level so the route signatures stay free of calls in defaults
_CAN_VIEW = require_permission("devtools", "view")
_CAN_CHANGE = require_permission("devtools", "change")


def _refuse(status: int, code: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code})


async def _out(db: DbSession, job: ScanReprocessJob) -> ScanReprocessJobOut:
    name = await db.scalar(select(Initiative.name).where(Initiative.id == job.initiative_id))
    who = None
    if job.created_by is not None:
        person = await db.get(Person, job.created_by)
        who = person.display_name if person else None
    return ScanReprocessJobOut(
        id=job.id, initiative_id=job.initiative_id, initiative_name=name or "",
        mode=job.mode, status=job.status, scans_total=job.scans_total,
        scans_done=job.scans_done, results=job.results, error=job.error,
        created_by_name=who, created_at=job.created_at,
        started_at=job.started_at, finished_at=job.finished_at)


@router.get("/moves", response_model=list[ScanReprocessMoveOut])
async def list_moves(db: DbSession, actor: AuthContext = _CAN_VIEW) -> list[dict]:
    """Unarchived moves with at least one eligible scan in the last 24 hours,
    most scans first."""
    since = datetime.now(UTC) - WINDOW
    # Candidates are the unarchived moves with any recent scan; each is then
    # counted through the runner's own eligibility query, so the two never drift.
    candidates = (await db.execute(
        select(Initiative.id, Initiative.name, Initiative.status)
        .where(Initiative.archived_at.is_(None),
               Initiative.id.in_(
                   select(ProcessedScan.initiative_id)
                   .where(ProcessedScan.scanned_at >= since))))).all()
    out = []
    for mid, name, status in candidates:
        n = await db.scalar(select(func.count()).select_from(
            eligible_scans_query(mid, since).subquery()))
        if n:
            out.append({"initiative_id": mid, "name": name, "status": status, "scans": n})
    out.sort(key=lambda m: (-m["scans"], m["name"]))
    return out


@router.post("", response_model=ScanReprocessJobOut, status_code=202)
async def create_job(body: ScanReprocessIn, db: DbSession,
                     actor: AuthContext = _CAN_CHANGE) -> ScanReprocessJobOut:
    if await db.get(Initiative, body.initiative_id) is None:
        raise _refuse(404, "initiative_not_found")
    active = await db.scalar(
        select(func.count()).select_from(ScanReprocessJob)
        .where(ScanReprocessJob.initiative_id == body.initiative_id,
               ScanReprocessJob.status.in_(("queued", "running"))))
    if active:
        raise _refuse(409, "reprocess_in_progress")
    job = ScanReprocessJob(initiative_id=body.initiative_id, mode=body.mode,
                           status="queued", created_by=actor.person.id)
    db.add(job)
    await db.commit()
    await db.refresh(job)
    return await _out(db, job)


@router.get("", response_model=ScanReprocessJobOut | None)
async def latest_job(db: DbSession, initiative_id: uuid.UUID,
                     actor: AuthContext = _CAN_VIEW) -> ScanReprocessJobOut | None:
    job = (await db.execute(
        select(ScanReprocessJob)
        .where(ScanReprocessJob.initiative_id == initiative_id)
        .order_by(ScanReprocessJob.created_at.desc(), ScanReprocessJob.id.desc())
        .limit(1))).scalar_one_or_none()
    return await _out(db, job) if job else None


@router.get("/{job_id}", response_model=ScanReprocessJobOut)
async def get_job(job_id: uuid.UUID, db: DbSession,
                  actor: AuthContext = _CAN_VIEW) -> ScanReprocessJobOut:
    job = await db.get(ScanReprocessJob, job_id)
    if job is None:
        raise _refuse(404, "job_not_found")
    return await _out(db, job)
