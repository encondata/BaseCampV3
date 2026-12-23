"""God mode — reveals the developer nav section.

This is a VISIBILITY toggle, not a permission. The server enforces the
`devtools` permission on every request regardless of god-mode state, so
guessing a word grants nothing: a non-developer who types the correct word
gets the same 404 as someone typing gibberish. That property is why this
needs no rate limiting — there is nothing behind the door to force.

The words live in SS_GOD_MODE_WORDS (server-side). A VITE_* equivalent
would be inlined into the portal bundle and readable from devtools.
"""

import secrets
import uuid
from datetime import UTC, datetime, timedelta

from botocore.exceptions import ClientError
from fastapi import APIRouter, HTTPException, Response
from sqlalchemy import delete, false, func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.schema import Column, Table

from serversherpa.api.deps import AuthContext, CurrentUser, DbSession, require_permission
from serversherpa.api.schemas import (
    CascadeDeleteIn, CascadePlanOut, DbBackupCreateIn, DbBackupItem,
    DbTestingChanges, DbTestingEndIn, DbTestingSessionOut, DbTestingStartIn,
    DbTestingStatusOut, DbTestingTableChange, GodModeIn, PendingDeleteCreateIn,
    PendingDeleteFailure, PendingDeleteOut, PendingDeleteReconcileOut,
    PendingDeleteReference,
)
from serversherpa.config import get_settings
from serversherpa.db.models import (
    Asset, AssetModel, AuditLog, Client, Container, DbBackup,
    DbTestingSession, Initiative, Partner, PendingDelete, Person,
    ProcessedScan, Site, SystemConfig, SystemProcess,
)
from serversherpa.devtools.cascade import (
    CascadeBlocked, Clears, clear_columns, deleted_with_target, execute_cascade,
    fk_ondelete, guarded_columns, label_expr, plan_cascade, references_to,
)
from serversherpa.devtools.testing.jobs import WORKING_STATUSES
from serversherpa.security.passwords import verify_password
from serversherpa.services.audit import audit
from serversherpa.services.db_backup import (
    PgDumpFailed, PgDumpUnavailable, encrypt_openssl, run_pg_dump,
)
from serversherpa.services.storage import delete_object, presign_get, put_object
from serversherpa.system.config_store import read_section

router = APIRouter(prefix="/devtools", tags=["devtools"])

# Session statuses considered "unfinished" — mirrors the partial unique
# index from migration 0059 (at most one such row ever exists).
UNFINISHED_STATUSES = (*WORKING_STATUSES, "active")


async def testing_session_unfinished(db: AsyncSession) -> bool:
    """True while a DB Testing session is snapshotting, active or reverting.
    Work that a revert can't undo (removing stored files, vacuuming) is
    refused meanwhile."""
    return await db.scalar(select(DbTestingSession.id).where(
        DbTestingSession.status.in_(UNFINISHED_STATUSES)).limit(1)) is not None


DB_TESTING_WORKER_NAME = "db-testing-worker"
WORKER_STALE_SECONDS = 30
AUTH_FAIL_WINDOW_MINUTES = 10
AUTH_FAIL_MAX = 5

# Frozen registry of every entity type god-mode is allowed to hard-delete.
# Never built from user input — a string that doesn't appear here as a key
# 422s before it can reach a query.
DELETABLE: dict[str, type] = {
    "person": Person,
    "client": Client,
    "partner": Partner,
    "site": Site,
    "asset": Asset,
    "asset_model": AssetModel,
    "container": Container,
    "initiative": Initiative,
    "processed_scan": ProcessedScan,
}


def _err(status: int, code: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, **extra})


# One refusal for every reason — wrong word, right word from a non-developer,
# feature unconfigured. Any variance between them is the leak this avoids.
_REFUSED = HTTPException(status_code=404, detail={"code": "not_found"})


def _word_matches(candidate: str) -> bool:
    raw = get_settings().god_mode_words.get_secret_value()
    words = [w.strip() for w in raw.split(",") if w.strip()]
    # Matching is case-insensitive: these are typed by hand into the palette,
    # and case carries no defensive value here (guessing grants nothing — see
    # the module docstring).
    #
    # Compare BYTES, not str: secrets.compare_digest raises TypeError on
    # non-ASCII str, so a palette query like "café" would 500 — which both
    # errors and breaks the identical-refusal property a 500 is distinguishable
    # from a 404. Encoding sidesteps it for any input.
    probe = candidate.casefold().encode("utf-8")
    # `any()` short-circuits, but the timing tells an attacker nothing usable.
    return any(secrets.compare_digest(probe, w.casefold().encode("utf-8"))
               for w in words)


@router.post("/unlock", include_in_schema=False)
async def unlock(body: GodModeIn, user: CurrentUser, db: DbSession) -> dict:
    # Order is deliberate: Python short-circuits `or`, so a wrong word never
    # even reaches the permission check. That's safe to skip because
    # `user.access.can(...)` is a pre-resolved in-memory dict lookup, not a
    # DB call or anything else with a measurable cost — there's no timing
    # signal for an attacker to learn from which branch short-circuited.
    if not _word_matches(body.word) or not user.access.can("devtools", "view"):
        raise _REFUSED
    audit(db, actor_id=user.person.id, entity_type="auth",
          entity_id=str(user.person.id), action="godmode.enable")
    await db.commit()
    return {"nav_color": get_settings().god_mode_nav_color}


def _out(marker: PendingDelete, name: str | None) -> PendingDeleteOut:
    return PendingDeleteOut(
        id=marker.id, entity_type=marker.entity_type,
        entity_id=marker.entity_id, entity_label=marker.entity_label,
        marked_by=marker.marked_by, marked_by_name=name,
        marked_at=marker.marked_at)


@router.get("/pending-deletes", response_model=list[PendingDeleteOut])
async def list_pending_deletes(
    db: DbSession,
    actor: AuthContext = require_permission("devtools", "view"),
) -> list[PendingDeleteOut]:
    rows = (await db.execute(
        select(PendingDelete, Person)
        .outerjoin(Person, Person.id == PendingDelete.marked_by)
        .order_by(PendingDelete.marked_at.desc()))).all()
    return [_out(marker, f"{p.first_name} {p.last_name}" if p else None)
            for marker, p in rows]


@router.post("/pending-deletes", response_model=PendingDeleteOut, status_code=201)
async def mark_pending_delete(
    body: PendingDeleteCreateIn,
    db: DbSession,
    actor: AuthContext = require_permission("devtools", "change"),
) -> PendingDeleteOut:
    model = DELETABLE.get(body.entity_type)
    if model is None:
        raise _err(422, "unknown_entity_type")
    if await db.get(model, body.entity_id) is None:
        raise _err(422, "entity_not_found")
    existing = await db.scalar(select(PendingDelete).where(
        PendingDelete.entity_type == body.entity_type,
        PendingDelete.entity_id == body.entity_id))
    if existing is not None:
        raise _err(409, "already_pending")
    marker = PendingDelete(
        entity_type=body.entity_type, entity_id=body.entity_id,
        entity_label=body.entity_label, marked_by=actor.person.id)
    db.add(marker)
    await db.commit()
    return _out(marker, f"{actor.person.first_name} {actor.person.last_name}")


@router.delete("/pending-deletes/{marker_id}", status_code=204)
async def unmark_pending_delete(
    marker_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("devtools", "change"),
) -> None:
    marker = await db.get(PendingDelete, marker_id)
    if marker is None:
        raise _err(404, "marker_not_found")
    await db.delete(marker)
    await db.commit()


# Pure association tables: rows here carry no data of their own beyond the
# link, so force mode may DELETE them outright when one of the linked records
# goes (a required column on a join row can never be nulled). Frozen — never
# derived from the schema, because "looks like a join table" is not a safe
# heuristic for rows that might carry real data (e.g. user_accounts also
# references people).
PURGE_ROW_TABLES = frozenset({
    "site_clients", "initiative_people", "initiative_links",
    "container_assets",
})


def _is_link(col: Column) -> bool:
    """True for one of the two sides an association row joins, which are its
    required references. Whatever else it points at (who packed the crate,
    who linked the site, where a worker worked) is a detail it can lose."""
    return (col.table.name in PURGE_ROW_TABLES
            and bool(col.foreign_keys) and not col.nullable)


def _force_action(table: Table, col: Column) -> str | None:
    """What a force delete does about one referencing column: "delete" its
    rows, "clear" the column, or leave it to the database's own ON DELETE
    CASCADE ("db_cascade") or SET NULL ("db_set_null"). None is a required
    column: force can't detach it, so it stops the delete. The reference list
    and the delete itself both ask here, so they can't disagree."""
    if _is_link(col) or deleted_with_target(col):
        return "delete"
    ondelete = fk_ondelete(table, col)
    if ondelete == "CASCADE":
        return "db_cascade"
    if ondelete == "SET NULL":
        return "db_set_null"
    return "clear" if col.nullable else None


async def _find_references(
    db: DbSession, model: type, entity_id: uuid.UUID,
) -> list[PendingDeleteReference]:
    """Walks the schema for every column that FKs to `model`'s primary key
    and reports which ones currently have rows pointing at `entity_id` —
    the "what's still using this" detail behind an fk_violation failure."""
    actions = {col: _force_action(table, col)
               for table, col, _parent in references_to(model.__table__)}
    clears: dict[Table, Clears] = {}
    for col, action in actions.items():
        if action == "clear":
            clears.setdefault(col.table, {})[col] = [entity_id]
    guarded: set[Column] = set()
    for table, columns in clears.items():
        gone = or_(false(), *(col == entity_id for col, action in actions.items()
                              if col.table is table and action in ("delete", "db_cascade")))
        guarded |= await guarded_columns(db, table, columns, gone)

    refs: list[PendingDeleteReference] = []
    for col, action in actions.items():
        table = col.table
        count = await db.scalar(
            select(func.count()).select_from(table).where(col == entity_id))
        if not count:
            continue
        label_query = (select(label_expr(table)).select_from(table)
                       .where(col == entity_id).limit(3))
        link = next((c for c in table.columns if _is_link(c) and c is not col), None)
        if link is not None:
            # a join row's own PK means nothing to a human — label it by
            # what it links (the site, for a site_clients row blocking a
            # client delete) instead
            side = next(iter(link.foreign_keys)).column
            label_query = (select(label_expr(side.table))
                           .select_from(table.join(side.table, link == side))
                           .where(col == entity_id).limit(3))
        labels = list(await db.scalars(label_query))
        refs.append(PendingDeleteReference(
            table=table.name, column=col.name, nullable=col.nullable,
            purgeable=action in ("delete", "db_cascade"),
            check_guarded=col in guarded,
            db_handled=fk_ondelete(table, col) in ("CASCADE", "SET NULL"),
            count=count, labels=[str(v) for v in labels]))
    return refs


async def _detach_references(
    db: DbSession, model: type, entity_id: uuid.UUID,
) -> dict[str, dict[str, int]]:
    """Force-mode mechanics, ahead of the delete, per `_force_action`: rows
    that go with the record are deleted (association rows it is a side of, a
    client's or partner's contact roles and profiles, the kiosk sign-ins
    locked to a move), and other nullable references are nulled. Columns with
    an ON DELETE rule are only counted: the database deletes or clears those
    rows with the record, and nulling them first would change what the row
    means (a watch on one move would become a watch on everything). A required
    column, or one a CHECK keeps non-null, is left alone; if it still blocks
    the delete, the IntegrityError path below reports it as a reference like
    any other failure.

    Returns the audit row's `changes`: what was done, per kind."""
    changes: dict[str, dict[str, int]] = {}

    def add(kind: str, key: str, count: int) -> None:
        if count:
            counts = changes.setdefault(kind, {})
            counts[key] = counts.get(key, 0) + count

    clears: dict[Table, Clears] = {}
    for table, col, _parent in references_to(model.__table__):
        action = _force_action(table, col)
        if action == "delete":
            result = await db.execute(delete(table).where(col == entity_id))
            add("removed_association_rows", table.name, result.rowcount)
        elif action == "clear":
            clears.setdefault(table, {})[col] = [entity_id]
        elif action is not None:
            count = await db.scalar(
                select(func.count()).select_from(table).where(col == entity_id)) or 0
            if action == "db_cascade":
                add("db_deleted_rows", table.name, count)
            else:
                add("db_cleared_references", f"{table.name}.{col.name}", count)
    for table, columns in clears.items():
        for key, count in (await clear_columns(db, table, columns)).items():
            add("nulled_references", key, count)
    return changes


async def _reconcile_markers(
    db: DbSession, actor: AuthContext, markers: list[PendingDelete],
    force: bool = False,
) -> PendingDeleteReconcileOut:
    """Hard-delete the given marked targets. Each target runs inside its own
    savepoint so one FK violation rolls back only that row, not the batch:
    a poisoned marker further down the list still gets its chance.

    `force` (single-marker reconcile only — bulk reconcile never sets it)
    detaches the target's references first (see _detach_references). What it
    can't detach is left alone, so if that still blocks the delete the
    IntegrityError path reports it exactly like any other fk_violation
    failure."""
    deleted = 0
    failed: list[PendingDeleteFailure] = []
    for marker in markers:
        model = DELETABLE[marker.entity_type]
        target_table = model.__table__
        target_pk = next(iter(target_table.primary_key.columns))
        try:
            async with db.begin_nested():
                exists = await db.scalar(
                    select(target_pk).where(target_pk == marker.entity_id))
                if exists is not None:
                    changes = (await _detach_references(db, model, marker.entity_id)
                               if force else {})
                    # Core DELETE, deliberately not db.delete(orm_obj): the ORM
                    # path runs relationship dependency rules that can raise a
                    # plain AssertionError (e.g. person ↔ user_account) instead
                    # of letting Postgres report the FK violation we catch below.
                    await db.execute(
                        delete(target_table).where(target_pk == marker.entity_id))
                    await db.flush()
                    audit(db, actor_id=actor.person.id,
                          entity_type=marker.entity_type,
                          entity_id=str(marker.entity_id), action="hard_delete",
                          changes=changes or None)
                # a target already gone is a success too — clear the marker
                await db.delete(marker)
                await db.flush()
        except IntegrityError:
            # savepoint rolled back automatically: the target, the marker,
            # any nulled references, and any audit row attempted inside this
            # block are all as if nothing happened — the marker is retained
            # for a later retry. The session is still usable post-rollback,
            # so we can look up what's still blocking right here.
            failed.append(PendingDeleteFailure(
                entity_type=marker.entity_type, entity_id=marker.entity_id,
                label=marker.entity_label, reason="fk_violation",
                references=await _find_references(db, model, marker.entity_id)))
            continue
        deleted += 1
    await db.commit()
    return PendingDeleteReconcileOut(deleted=deleted, failed=failed)


@router.post("/pending-deletes/reconcile", response_model=PendingDeleteReconcileOut)
async def reconcile_pending_deletes(
    db: DbSession,
    actor: AuthContext = require_permission("devtools", "change"),
) -> PendingDeleteReconcileOut:
    markers = list(await db.scalars(
        select(PendingDelete).order_by(PendingDelete.marked_at)))
    return await _reconcile_markers(db, actor, markers)


@router.post("/pending-deletes/{marker_id}/reconcile",
             response_model=PendingDeleteReconcileOut)
async def reconcile_pending_delete(
    marker_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("devtools", "change"),
    force: bool = False,
) -> PendingDeleteReconcileOut:
    """Hard-delete a single marked target — same semantics and summary
    shape as the bulk reconcile, scoped to one marker. `force=true` first
    detaches what the reference list says it can (see _detach_references);
    bulk reconcile has no such switch."""
    marker = await db.get(PendingDelete, marker_id)
    if marker is None:
        raise _err(404, "marker_not_found")
    return await _reconcile_markers(db, actor, [marker], force=force)


async def _load_marker(db: DbSession, marker_id: uuid.UUID) -> PendingDelete:
    marker = await db.get(PendingDelete, marker_id)
    if marker is None:
        raise _err(404, "marker_not_found")
    return marker


def _protected_tables(model: type) -> frozenset[str]:
    """Every reconcile-able entity's table, INCLUDING the target's own:
    those are all records in their own right and must never be collateral.
    Deleting a person must never quietly delete a site — and, just as much,
    must never quietly delete another person. The target's own table stays
    in this set on purpose: today every self-reference in the schema
    (people.created_by, auth_sessions.replaced_by) is nullable, so it
    classifies as `clear` before collect_levels ever checks
    protected_tables — but a required self-referencing FK added later must
    still be refused rather than purge sibling rows out from under the
    walk."""
    return frozenset(m.__table__.name for m in DELETABLE.values())


@router.get("/pending-deletes/{marker_id}/cascade-preview",
            response_model=CascadePlanOut)
async def cascade_preview(
    marker_id: uuid.UUID,
    db: DbSession,
    _actor: AuthContext = require_permission("devtools", "change"),
) -> CascadePlanOut:
    """Everything a cascade delete would destroy or detach for one marker.
    Writes nothing — the same walk the delete runs, reported instead of
    applied, so the two can never disagree (see plan_cascade for what the
    database does further down)."""
    marker = await _load_marker(db, marker_id)
    model = DELETABLE[marker.entity_type]
    plan = await plan_cascade(
        db, model, marker.entity_id, entity_type=marker.entity_type,
        label=marker.entity_label, protected_tables=_protected_tables(model))
    return CascadePlanOut(**plan.__dict__)


@router.post("/pending-deletes/{marker_id}/cascade-delete",
             response_model=PendingDeleteReconcileOut)
async def cascade_delete(
    marker_id: uuid.UUID,
    body: CascadeDeleteIn,
    db: DbSession,
    actor: AuthContext = require_permission("devtools", "change"),
) -> PendingDeleteReconcileOut:
    """Delete a marked record and every row attached to it. Irreversible,
    so the caller must type the record's own label back: a stale preview in
    a forgotten tab cannot destroy whatever now sits at this marker."""
    marker = await _load_marker(db, marker_id)
    if not marker.entity_label.strip():
        raise _err(422, "label_unavailable")
    if body.confirm_label.strip() != marker.entity_label.strip():
        raise _err(422, "label_mismatch")

    model = DELETABLE[marker.entity_type]
    target_table = model.__table__
    target_pk = next(iter(target_table.primary_key.columns))
    entity_type, entity_id = marker.entity_type, marker.entity_id
    label = marker.entity_label
    try:
        async with db.begin_nested():
            counts = await execute_cascade(
                db, model, entity_id,
                protected_tables=_protected_tables(model))
            await db.execute(
                delete(target_table).where(target_pk == entity_id))
            await db.flush()
            audit(db, actor_id=actor.person.id, entity_type=entity_type,
                  entity_id=str(entity_id), action="cascade_delete",
                  changes={"label": label, **counts})
            await db.delete(marker)
            await db.flush()
    except CascadeBlocked as exc:
        raise _err(409, "cascade_blocked", reasons=exc.reasons) from exc
    except IntegrityError:
        await db.rollback()
        return PendingDeleteReconcileOut(deleted=0, failed=[
            PendingDeleteFailure(
                entity_type=entity_type, entity_id=entity_id, label=label,
                reason="fk_violation",
                references=await _find_references(db, model, entity_id))])
    await db.commit()
    return PendingDeleteReconcileOut(deleted=1, failed=[])


# ── db backups ───────────────────────────────────────────────────────


def _backup_out(backup: DbBackup, name: str | None,
                download_url: str | None = None) -> DbBackupItem:
    return DbBackupItem(
        id=backup.id, filename=backup.filename, size_bytes=backup.size_bytes,
        encrypted=backup.encrypted, purpose=backup.purpose,
        created_at=backup.created_at, created_by=backup.created_by,
        created_by_name=name, download_url=download_url)


@router.get("/backups", response_model=list[DbBackupItem])
async def list_db_backups(
    db: DbSession,
    actor: AuthContext = require_permission("devtools", "view"),
) -> list[DbBackupItem]:
    rows = (await db.execute(
        select(DbBackup, Person)
        .outerjoin(Person, Person.id == DbBackup.created_by)
        .order_by(DbBackup.created_at.desc()))).all()
    return [_backup_out(backup, f"{p.first_name} {p.last_name}" if p else None)
            for backup, p in rows]


@router.post("/backups", response_model=DbBackupItem)
async def create_db_backup(
    body: DbBackupCreateIn,
    db: DbSession,
    actor: AuthContext = require_permission("devtools", "change"),
) -> DbBackupItem:
    settings = get_settings()
    if body.encrypt:
        # The dump is encrypted with the CALLER's own account password, so
        # we must be certain it's really theirs before we ever touch
        # pg_dump — nothing downstream of this check may see or store
        # body.password.
        if not body.password:
            raise _err(422, "password_required")
        if not verify_password(actor.account.password_hash, body.password,
                               pepper=settings.password_pepper.get_secret_value()):
            raise _err(403, "invalid_password")

    try:
        dump = await run_pg_dump(settings.database_url.get_secret_value())
    except PgDumpUnavailable:
        raise _err(500, "pg_dump_unavailable") from None
    except PgDumpFailed:
        raise _err(500, "pg_dump_failed") from None

    if body.encrypt:
        blob = encrypt_openssl(dump, body.password or "")
        suffix, content_type = ".sql.enc", "application/octet-stream"
    else:
        blob = dump
        suffix, content_type = ".sql", "application/sql"
    now = datetime.now(UTC)
    filename = f"serversherpa_backup_{now.strftime('%Y%m%d_%H%M%S')}{suffix}"
    key = f"backups/{uuid.uuid4()}{suffix}"
    await put_object(key, blob, content_type)

    backup = DbBackup(filename=filename, storage_key=key,
                      size_bytes=len(blob), encrypted=body.encrypt,
                      purpose="manual", created_by=actor.person.id)
    db.add(backup)
    await db.flush()

    # changes carries only filename + size + mode — never the password,
    # and never anything that could reconstruct it
    audit(db, actor_id=actor.person.id, entity_type="system",
          entity_id=str(backup.id), action="backup.create",
          changes={"filename": filename, "size_bytes": len(blob),
                   "encrypted": body.encrypt})
    await db.commit()

    return _backup_out(
        backup, f"{actor.person.first_name} {actor.person.last_name}",
        download_url=presign_get(key, download_filename=filename))


@router.get("/backups/{backup_id}/download")
async def download_db_backup(
    backup_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("devtools", "view"),
) -> dict:
    backup = await db.get(DbBackup, backup_id)
    if backup is None:
        raise _err(404, "not_found")
    return {"url": presign_get(backup.storage_key,
                               download_filename=backup.filename)}


@router.delete("/backups/{backup_id}", status_code=204)
async def delete_db_backup(
    backup_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("devtools", "change"),
) -> None:
    """Delete a backup and its stored file. Refused with 409 `snapshot_in_use`
    while an unfinished DB Testing session points at it: without the snapshot
    the test changes could never be reverted. A session that ended or failed
    never reads its snapshot again (only an `active` one can be ended, and the
    worker only picks up WORKING_STATUSES), so that one can go."""
    # Both locks last until the commit below. The backup's keeps a session
    # from being pointed at it, the sessions' keep them in the state checked.
    backup = await db.scalar(
        select(DbBackup).where(DbBackup.id == backup_id).with_for_update())
    if backup is None:
        raise _err(404, "not_found")
    sessions = await db.scalars(
        select(DbTestingSession.status)
        .where(DbTestingSession.snapshot_backup_id == backup_id).with_for_update())
    if any(status in UNFINISHED_STATUSES for status in sessions):
        raise _err(409, "snapshot_in_use")
    try:
        await delete_object(backup.storage_key)
    except ClientError as exc:
        # the row is the source of truth here — an object already gone
        # (or never written) is not a failure worth reporting
        if exc.response.get("Error", {}).get("Code") not in ("NoSuchKey", "404"):
            raise
    await db.delete(backup)
    audit(db, actor_id=actor.person.id, entity_type="system",
          entity_id=str(backup_id), action="backup.delete",
          changes={"filename": backup.filename, "size_bytes": backup.size_bytes})
    await db.commit()


# ── db testing mode ───────────────────────────────────────────────────


def _session_out(session: DbTestingSession, name: str | None,
                 filename: str | None = None) -> DbTestingSessionOut:
    return DbTestingSessionOut(
        id=session.id, status=session.status,
        snapshot_backup_id=session.snapshot_backup_id,
        snapshot_filename=filename,
        started_by=session.started_by, started_by_name=name,
        started_at=session.started_at, ended_at=session.ended_at,
        ended_with=session.ended_with, error=session.error)


async def _backup_filename(db: DbSession, backup_id) -> str | None:
    """db_backups.filename for a snapshot_backup_id — null while
    snapshotting (no backup row yet) or if the backup row is gone."""
    if backup_id is None:
        return None
    backup = await db.get(DbBackup, backup_id)
    return backup.filename if backup is not None else None


async def _person_name(db: DbSession, person_id) -> str | None:
    if person_id is None:
        return None
    person = await db.get(Person, person_id)
    return f"{person.first_name} {person.last_name}" if person is not None else None


async def _worker_online(db: DbSession) -> bool:
    row = await db.get(SystemProcess, DB_TESTING_WORKER_NAME)
    if row is None or row.heartbeat_at is None:
        return False
    age = (datetime.now(UTC) - row.heartbeat_at).total_seconds()
    return age < WORKER_STALE_SECONDS


async def _require_testing_password(
    actor: AuthContext, password: str, db: DbSession,
) -> None:
    """Constant-time compare against SS_DB_TESTING_PASSWORD. A wrong
    password is audited (never the password itself) and rate-limited: 5
    failures in 10 minutes for the same person → 429, counted straight off
    the audit rows rather than a separate counter table.

    No password configured (unset or empty) → 503 regardless of what the
    caller sent: there is nothing to compare against, so this is a
    deployment problem, not an auth failure — nothing is audited or
    counted toward the lockout."""
    configured = get_settings().db_testing_password
    expected = configured.get_secret_value() if configured is not None else ""
    if not expected:
        raise _err(503, "db_testing_password_not_configured")

    cutoff = datetime.now(UTC) - timedelta(minutes=AUTH_FAIL_WINDOW_MINUTES)
    recent_failures = await db.scalar(
        select(func.count()).select_from(AuditLog).where(
            AuditLog.actor_person_id == actor.person.id,
            AuditLog.action == "db_testing.auth_failed",
            AuditLog.at >= cutoff))
    if (recent_failures or 0) >= AUTH_FAIL_MAX:
        raise _err(429, "too_many_attempts")

    if not secrets.compare_digest(
            password.encode("utf-8"), expected.encode("utf-8")):
        audit(db, actor_id=actor.person.id, entity_type="system",
              entity_id="db_testing", action="db_testing.auth_failed",
              changes={})
        await db.commit()
        raise _err(403, "invalid_testing_password")


async def _table_changes(db: DbSession, row_counts: dict) -> list[DbTestingTableChange]:
    """Diff `row_counts` (captured by the worker from `pg_tables` — every
    public table, ORM-mapped or not) against live counts using the same
    raw `SELECT count(*)` the worker used to capture them — not an
    `Base.metadata.tables` lookup, which would silently skip a table with
    no ORM model (e.g. `alembic_version`) and under-report changes there."""
    changes: list[DbTestingTableChange] = []
    for table, before in row_counts.items():
        try:
            after = await db.scalar(text(f'SELECT count(*) FROM "{table}"'))
        except Exception:
            after = None
        if after is None:
            continue
        delta = after - before
        if delta != 0:
            changes.append(DbTestingTableChange(
                table=table, before=before, after=after, delta=delta))
    return changes


async def _compute_changes(db: DbSession, session: DbTestingSession) -> DbTestingChanges:
    tables = await _table_changes(db, session.row_counts or {})
    audit_rows = await db.scalar(
        select(func.count()).select_from(AuditLog)
        .where(AuditLog.at >= session.audit_watermark)) or 0
    return DbTestingChanges(audit_rows=audit_rows, tables=tables,
                            since=session.audit_watermark)


@router.get("/db-testing/status", response_model=DbTestingStatusOut)
async def db_testing_status(
    db: DbSession,
    actor: AuthContext = require_permission("devtools", "view"),
) -> DbTestingStatusOut:
    session = await db.scalar(
        select(DbTestingSession).where(
            DbTestingSession.status.in_(UNFINISHED_STATUSES)))
    session_out = None
    changes = None
    if session is not None:
        session_out = _session_out(
            session, await _person_name(db, session.started_by),
            await _backup_filename(db, session.snapshot_backup_id))
        if session.status == "active":
            changes = await _compute_changes(db, session)

    recent_rows = (await db.execute(
        select(DbTestingSession, Person, DbBackup)
        .outerjoin(Person, Person.id == DbTestingSession.started_by)
        .outerjoin(DbBackup, DbBackup.id == DbTestingSession.snapshot_backup_id)
        .where(DbTestingSession.status.in_(("ended", "failed")))
        .order_by(DbTestingSession.started_at.desc())
        .limit(10))).all()
    recent = [_session_out(s, f"{p.first_name} {p.last_name}" if p else None,
                           b.filename if b is not None else None)
              for s, p, b in recent_rows]

    return DbTestingStatusOut(
        session=session_out, changes=changes, recent=recent,
        worker_online=await _worker_online(db))


@router.post("/db-testing/start", response_model=DbTestingSessionOut, status_code=202)
async def db_testing_start(
    body: DbTestingStartIn,
    db: DbSession,
    actor: AuthContext = require_permission("devtools", "change"),
) -> DbTestingSessionOut:
    await _require_testing_password(actor, body.password, db)

    existing = await db.scalar(
        select(DbTestingSession).where(
            DbTestingSession.status.in_(UNFINISHED_STATUSES)))
    if existing is not None:
        raise _err(409, "session_active")

    if not await _worker_online(db):
        raise _err(503, "worker_offline")

    now = datetime.now(UTC)
    session = DbTestingSession(
        status="snapshotting", row_counts={}, audit_watermark=now,
        started_by=actor.person.id, started_at=now)
    db.add(session)
    await db.flush()
    audit(db, actor_id=actor.person.id, entity_type="system",
          entity_id=str(session.id), action="db_testing.start", changes={})
    await db.commit()
    return _session_out(session, f"{actor.person.first_name} {actor.person.last_name}")


@router.post("/db-testing/end", response_model=DbTestingSessionOut)
async def db_testing_end(
    body: DbTestingEndIn,
    db: DbSession,
    response: Response,
    actor: AuthContext = require_permission("devtools", "change"),
) -> DbTestingSessionOut:
    await _require_testing_password(actor, body.password, db)

    # Locked, so that a second end waits for this one and then finds no active
    # session. Nothing here takes a lock on the snapshot's backup row, which
    # delete_db_backup locks before the session.
    session = await db.scalar(
        select(DbTestingSession).where(DbTestingSession.status == "active")
        .with_for_update())
    if session is None:
        raise _err(409, "session_not_active")

    # A revert with no live worker would just park the session in
    # 'reverting' forever (banner stuck, a new start refused as 409, no
    # cancel API) — same guard as start. "Keep" needs no worker at all.
    if body.revert and not await _worker_online(db):
        raise _err(503, "worker_offline")

    audit(db, actor_id=actor.person.id, entity_type="system",
          entity_id=str(session.id), action="db_testing.end",
          changes={"revert": body.revert})

    if body.revert:
        session.status = "reverting"
        # a fresh phase to claim — clear the snapshot phase's claim so the
        # worker (which may or may not be the same process) picks it up
        # immediately rather than waiting out the stale-heartbeat window
        session.worker_id = None
        session.heartbeat_at = None
        response.status_code = 202
    else:
        row = await db.get(SystemConfig, "admin")
        if row is not None and session.previous_banner is not None:
            row.data = session.previous_banner
            row.updated_at = datetime.now(UTC)
        session.status = "ended"
        session.ended_with = "kept"
        session.ended_at = datetime.now(UTC)

    await db.commit()
    return _session_out(
        session, f"{actor.person.first_name} {actor.person.last_name}",
        await _backup_filename(db, session.snapshot_backup_id))
