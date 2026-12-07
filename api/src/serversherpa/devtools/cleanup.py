"""Data cleanup: remove data that can never be used again, on demand.

A *group* (sign-in leftovers, old history, deleted files) holds several
*categories*. Each category knows how to count what it would remove
(`count`, used by the preview) and how to remove it (`purge`, used by a
run). Later groups plug into the same registry.

A purge deletes in chunks of CHUNK_SIZE rows, each chunk in its own
committed transaction, so a big table never holds one huge transaction.
Stored files are deleted only after the chunk that referenced them has
committed; a failed file delete is counted and logged, never fatal.
"""

import logging
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import (
    ColumnElement,
    DateTime,
    String,
    and_,
    case,
    cast,
    delete,
    exists,
    false,
    func,
    not_,
    or_,
    select,
    text,
    union,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from serversherpa.config import get_settings
from serversherpa.db.models import (
    Attachment,
    AuthSession,
    Client,
    EmailOutbox,
    GeneratedLabel,
    ImportJob,
    LabelFont,
    LabelGenerationRun,
    LabelImage,
    Note,
    Notification,
    Partner,
    PasswordResetToken,
    Person,
    ReportRun,
    SpecLookupJob,
    StatusRuleExecution,
    SystemConfig,
    TrustedDevice,
)
from serversherpa.learning.models import LearningSession
from serversherpa.notifications.password_reminders import KIND as PASSWORD_EXPIRING_KIND
from serversherpa.services import storage

logger = logging.getLogger("serversherpa.devtools.cleanup")

# Rows per committed delete. A module constant so tests can lower it.
CHUNK_SIZE = 5000

MIN_AGE_DAYS = 1
MAX_AGE_DAYS = 3650


class CleanupError(Exception):
    """A request the framework refuses; `code` is the API error code."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class CategoryResult:
    key: str
    rows_deleted: int = 0
    files_deleted: int = 0
    files_kept: int = 0
    files_failed: int = 0


class CleanupFailed(CleanupError):
    """A run raised partway. `results` holds what was already committed
    (finished categories plus the failing one's chunks so far); `message`
    is a short description of the error for the audit row."""

    def __init__(self, results: list["CategoryResult"], cause: BaseException):
        super().__init__("cleanup_failed")
        self.results = results
        self.message = f"{type(cause).__name__}: {cause}".splitlines()[0][:300]


CountFn = Callable[[AsyncSession, datetime | None], Awaitable[tuple[int, int]]]
PurgeFn = Callable[[async_sessionmaker, datetime | None], Awaitable[CategoryResult]]


@dataclass(frozen=True)
class Category:
    key: str
    label: str
    description: str
    # (rows, stored files) a run would remove right now
    count: CountFn
    purge: PurgeFn
    # the optional app (an SS_APPS name) the rows belong to: switched off,
    # the category is neither listed nor run. None: always there
    app: str | None = None


@dataclass(frozen=True)
class Group:
    key: str
    label: str
    description: str
    needs_age: bool
    categories: tuple[Category, ...] = field(default_factory=tuple)


def live_categories(group: Group) -> tuple[Category, ...]:
    """The group's categories, minus any whose app is switched off. Read on
    every call, never cached: tests change SS_APPS between calls."""
    settings = get_settings()
    return tuple(c for c in group.categories if c.app is None or settings.app_on(c.app))


async def cutoff_for(db: AsyncSession, older_than_days: int | None) -> datetime | None:
    """`now() - N days` on the DATABASE clock (so the app server's clock and
    time zone never decide what counts as old). None when no age applies."""
    if older_than_days is None:
        return None
    return await db.scalar(
        text("SELECT now() - make_interval(days => :n)"), {"n": older_than_days})


async def delete_objects(keys: Iterable[str], result: CategoryResult) -> None:
    """Delete stored objects once the rows that used them are gone. Call
    AFTER the chunk commits. A failure is counted and logged (the error's
    class and S3 code only: botocore's message carries the endpoint); it
    never stops the run and is not retried."""
    for key in keys:
        try:
            await storage.delete_object(key)
        except Exception as exc:  # noqa: BLE001 - counted, the run goes on
            logger.warning("cleanup: could not delete object %s: %s", key,
                           storage.loggable(exc))
            result.files_failed += 1
        else:
            result.files_deleted += 1


BeforeDelete = Callable[
    [AsyncSession, list[uuid.UUID], CategoryResult], Awaitable[Iterable[str]]]
# (session, candidate keys) -> the keys a kept row still uses
StillUsed = Callable[[AsyncSession, set[str]], Awaitable[set[str]]]


async def purge_in_chunks(
    maker: async_sessionmaker, model, where: ColumnElement[bool],
    result: CategoryResult, *, before: BeforeDelete | None = None,
    still_used: StillUsed | None = None,
) -> None:
    """Delete the `model` rows matching `where`, CHUNK_SIZE at a time.

    Each chunk is one transaction: pick up to CHUNK_SIZE ids, run `before`
    (which fixes up rows that reference them and returns the candidate
    storage keys), delete the ids that still match `where` (a row that
    changed state since the select survives), then, when `still_used` is
    given, ask it which of the candidate keys a kept row still uses (it runs
    after the delete, in the same transaction, so the rows just deleted do
    not count). Those keys are kept and counted once in `files_kept`; the
    rest are deleted from storage after the commit. Stops when a chunk comes
    back short; raises if the same ids come back after a chunk that deleted
    nothing.

    `result` is updated as each chunk commits. If anything raises, the
    exception carries it as `partial_result` so the caller can report what
    was already removed."""
    # Objects found in use so far. A set, so an object that stays in use
    # across several chunks counts once; one that is freed by a later chunk
    # leaves the set, so files_kept is what is still kept when the run ends.
    kept_keys: set[str] = set()
    # ids of a full chunk that deleted nothing; if the very same ids come back
    # the next time round, nothing will ever change and we would loop forever
    stalled: set[uuid.UUID] | None = None
    try:
        while True:
            async with maker() as session:
                ids = list((await session.execute(
                    select(model.id).where(where).limit(CHUNK_SIZE))).scalars())
                if not ids:
                    return
                if stalled is not None and set(ids) == stalled:
                    raise RuntimeError(
                        f"cleanup made no progress on {model.__tablename__}")
                keys: list[str] = []
                if before is not None:
                    keys = list(dict.fromkeys(await before(session, ids, result)))
                # `where` is checked again here: a row that changed state since
                # the select (a job restarted, a notification marked unread)
                # no longer matches, so it survives
                deleted = await session.execute(
                    delete(model).where(model.id.in_(ids), where))
                # A full chunk where every row changed state removes nothing,
                # and those rows no longer match `where`, so the next select
                # moves on. Only the same ids coming back means no progress.
                stalled = set(ids) if deleted.rowcount == 0 else None
                used: set[str] = set()
                if still_used is not None and keys:
                    used = await still_used(session, set(keys))
                    keys = [k for k in keys if k not in used]
                await session.commit()
                result.rows_deleted += deleted.rowcount
                kept_keys = (kept_keys | used) - set(keys)
                result.files_kept = len(kept_keys)
            await delete_objects(keys, result)
            if len(ids) < CHUNK_SIZE:
                return
    except Exception as exc:
        exc.partial_result = result  # type: ignore[attr-defined]
        raise


async def _count_rows(db: AsyncSession, model, where: ColumnElement[bool]) -> int:
    return await db.scalar(select(func.count()).select_from(model).where(where)) or 0


# ── sign-in leftovers ────────────────────────────────────────────────

# Expired only. A rotated or revoked session still inside its lifetime is
# kept: refresh-token reuse detection looks it up to spot a replayed token.
#
# An expired session that a kept (unexpired) session still points at through
# replaced_by is kept too. A rotated row must point at its successor
# (auth_sessions_rotation_pair_check), so the pointer cannot be cleared
# without turning a spent token back into a live one. Real rotations share
# one absolute deadline, so this only matters for odd data.
def _expired_sessions() -> ColumnElement[bool]:
    successor = aliased(AuthSession)
    still_needed = exists().where(
        successor.replaced_by == AuthSession.id, successor.expires_at >= func.now())
    return and_(AuthSession.expires_at < func.now(), ~still_needed)


def _spent_reset_links() -> ColumnElement[bool]:
    return or_(PasswordResetToken.used_at.is_not(None),
               PasswordResetToken.expires_at < func.now())


def _dead_trusted_browsers() -> ColumnElement[bool]:
    return or_(TrustedDevice.revoked_at.is_not(None),
               TrustedDevice.expires_at < func.now())


# A learn session has no refresh token, so nothing looks a dead one up again.
def _dead_learn_sessions() -> ColumnElement[bool]:
    return or_(LearningSession.revoked_at.is_not(None),
               LearningSession.expires_at < func.now())


async def _count_sessions(db: AsyncSession, _cutoff: datetime | None) -> tuple[int, int]:
    return await _count_rows(db, AuthSession, _expired_sessions()), 0


async def _release_replaced_by(
    session: AsyncSession, ids: list[uuid.UUID], _result: CategoryResult,
) -> Iterable[str]:
    """auth_sessions.replaced_by is a NO ACTION self-reference, so a row
    about to go cannot still be pointed at. Whatever points at one is an
    expired row that a later chunk deletes (a rotation chain): clear its
    pointer, and its rotated_at with it (the pair check). It is expired, so
    it cannot be used in the meantime. Kept rows are never in this set; see
    _expired_sessions."""
    await session.execute(
        update(AuthSession).where(AuthSession.replaced_by.in_(ids))
        .values(replaced_by=None, rotated_at=None))
    return ()


async def _purge_sessions(maker: async_sessionmaker, _cutoff: datetime | None) -> CategoryResult:
    result = CategoryResult("sessions")
    await purge_in_chunks(maker, AuthSession, _expired_sessions(), result,
                          before=_release_replaced_by)
    return result


async def _count_reset_links(db: AsyncSession, _cutoff: datetime | None) -> tuple[int, int]:
    return await _count_rows(db, PasswordResetToken, _spent_reset_links()), 0


async def _purge_reset_links(maker: async_sessionmaker, _cutoff: datetime | None) -> CategoryResult:
    result = CategoryResult("reset_links")
    await purge_in_chunks(maker, PasswordResetToken, _spent_reset_links(), result)
    return result


async def _count_trusted_browsers(db: AsyncSession, _cutoff: datetime | None) -> tuple[int, int]:
    return await _count_rows(db, TrustedDevice, _dead_trusted_browsers()), 0


async def _purge_trusted_browsers(
    maker: async_sessionmaker, _cutoff: datetime | None,
) -> CategoryResult:
    result = CategoryResult("trusted_browsers")
    await purge_in_chunks(maker, TrustedDevice, _dead_trusted_browsers(), result)
    return result


# ── stored files: who still uses a key ───────────────────────────────

# Each table that holds a storage key, as (model, key column, "this row
# is a kept row" filter or None). Soft-deleted attachments, fonts and label
# images do not count: nothing can reach their object any more. The company
# logo's key lives in the system config's branding section (JSON).
def _key_sources() -> list[tuple[type, ColumnElement, ColumnElement | None]]:
    return [
        (Attachment, Attachment.storage_key, Attachment.deleted_at.is_(None)),
        (ReportRun, ReportRun.storage_key, None),
        (ImportJob, ImportJob.file_key, None),
        (Person, Person.avatar_key, None),
        (Client, Client.logo_key, None),
        (Partner, Partner.logo_key, None),
        (LabelFont, LabelFont.storage_key, LabelFont.deleted_at.is_(None)),
        (LabelImage, LabelImage.storage_key, LabelImage.deleted_at.is_(None)),
        (SystemConfig, SystemConfig.data["company_logo_key"].astext,
         SystemConfig.section == "branding"),
    ]


async def keys_in_use(db: AsyncSession, keys: set[str]) -> set[str]:
    """Which of `keys` a kept row still references. Call it AFTER deleting
    the rows whose keys you are asking about, in the same transaction, so
    those rows do not count as users of their own file."""
    keys = {k for k in keys if k}
    if not keys:
        return set()
    found: set[str] = set()
    for _model, column, alive in _key_sources():
        query = select(column).where(column.in_(keys))
        if alive is not None:
            query = query.where(alive)
        found.update((await db.scalars(query)).all())
    return found


async def _count_unused_keys(
    db: AsyncSession, model, key_column, where: ColumnElement[bool],
) -> int:
    """How many distinct stored objects a purge of `model` rows matching
    `where` would delete: their keys, minus any key a row that is NOT being
    purged still uses. A run deletes in chunks and sees rows of later chunks
    as kept for the moment, so an object shared by purged rows
    that straddle a chunk boundary is counted here once, and the run's own
    `files_kept` ends up the same (an object freed by a later chunk leaves
    the kept set). The one difference is timing: a run sees rows added or
    changed after the preview."""
    kept = []
    for src_model, column, alive in _key_sources():
        query = select(column).where(column.is_not(None), column != "").correlate(None)
        if alive is not None:
            query = query.where(alive)
        if src_model is model:
            # the purged rows of this very table are not kept rows. IS NOT
            # TRUE (not NOT): a NULL test result must still count as kept.
            query = query.where(where.is_not(True))
        kept.append(query)
    return await db.scalar(
        select(func.count(func.distinct(key_column)))
        .where(where, key_column.is_not(None), key_column != "",
               key_column.not_in(union(*kept)))) or 0


def _chunk_keys(model, key_column) -> BeforeDelete:
    """A `before` hook: the chunk's stored objects, to be filtered through
    keys_in_use once the rows are gone."""
    async def keys(session: AsyncSession, ids: list[uuid.UUID], _result: CategoryResult):
        return (await session.scalars(
            select(key_column).where(model.id.in_(ids), key_column.is_not(None),
                                     key_column != ""))).all()
    return keys


# ── old history ──────────────────────────────────────────────────────

# Terminal statuses, taken from the workers (and the CHECK constraints where
# a table has one). Never queued, running, sending, preview or draft rows.
MAIL_DONE = ("sent", "failed", "skipped")                  # mail/delivery.py
IMPORT_DONE = ("completed", "failed", "cancelled")         # imports/worker.py _finish
REPORT_DONE = ("completed", "failed")                      # reports/worker.py _finish
LABEL_RUN_DONE = ("completed", "failed", "canceled")       # label_generation_runs_status_check
SPEC_JOB_DONE = ("done", "failed")                         # spec_lookup_jobs_status_check

def _old_mail(cutoff: datetime) -> ColumnElement[bool]:
    return and_(EmailOutbox.status.in_(MAIL_DONE), EmailOutbox.created_at < cutoff)


# Read or hidden. An approval card still waiting (state pending/open) stays
# whatever its age: the inbox popover is where it is decided.
#
# A password-expiry reminder stays until the password expires: the hourly
# reminder sweep (notifications/password_reminders.py) looks for an existing
# row with the same expires_at and stage, and would send it again. Its
# payload.expires_at is an ISO-8601 timestamp with an offset; the cast is
# guarded by the pattern so a malformed value can never fail the delete (such
# a row is not a live reminder).
_ISO_TIMESTAMP = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$"


def _live_password_reminder() -> ColumnElement[bool]:
    expires = Notification.payload["expires_at"].astext
    due = case((expires.op("~")(_ISO_TIMESTAMP), cast(expires, DateTime(timezone=True))))
    return func.coalesce(
        and_(Notification.kind == PASSWORD_EXPIRING_KIND, due > func.now()), false())


def _old_notifications(cutoff: datetime) -> ColumnElement[bool]:
    return and_(
        or_(Notification.read_at.is_not(None), Notification.dismissed_at.is_not(None)),
        Notification.created_at < cutoff,
        func.coalesce(Notification.payload["state"].astext, "").not_in(("pending", "open")),
        not_(_live_password_reminder()))


# Jobs and runs need a terminal status AND a finish time before the cutoff;
# a row with no finish time is never old enough.
#
# A failed Create-a-move draft (kind move_setup) is not finished work: any
# edit reopens it, and the draft sweep (imports/jobs.py) owns its cleanup, so
# it is never purged here. Every other move_setup row (a created move) is.
#
# A From-To file check that validated (kind move_assets, phase validate,
# status completed) is not finished either: the user can still click Import,
# with no age limit, and the commit re-reads the uploaded file. Only that
# kind: other kinds sit at the default phase "validate" for good.
#
# A draft points at its From-To file check (a move_assets job) through
# payload.assets.check_job_id, which is not an FK. A check a draft that stays
# still points at stays too, however old it is. A draft that is itself being
# purged does not count.
def _import_goes(job, cutoff: datetime) -> ColumnElement[bool]:
    return and_(job.status.in_(IMPORT_DONE), job.finished_at < cutoff,
                ~and_(job.kind == "move_setup", job.status == "failed"),
                ~and_(job.kind == "move_assets", job.phase == "validate",
                      job.status == "completed"))


def _old_imports(cutoff: datetime) -> ColumnElement[bool]:
    draft = aliased(ImportJob)
    needed = exists().where(
        draft.kind == "move_setup",
        draft.payload["assets"]["check_job_id"].astext == cast(ImportJob.id, String),
        func.coalesce(_import_goes(draft, cutoff), false()).is_(False))
    return and_(_import_goes(ImportJob, cutoff), ~needed)


def _old_reports(cutoff: datetime) -> ColumnElement[bool]:
    return and_(ReportRun.status.in_(REPORT_DONE), ReportRun.finished_at < cutoff)


def _old_label_runs(cutoff: datetime) -> ColumnElement[bool]:
    return and_(LabelGenerationRun.status.in_(LABEL_RUN_DONE),
                LabelGenerationRun.finished_at < cutoff)


def _old_spec_lookups(cutoff: datetime) -> ColumnElement[bool]:
    return and_(SpecLookupJob.status.in_(SPEC_JOB_DONE), SpecLookupJob.finished_at < cutoff)


def _old_rule_logs(cutoff: datetime) -> ColumnElement[bool]:
    return StatusRuleExecution.executed_at < cutoff


async def _count_mail(db: AsyncSession, cutoff: datetime | None) -> tuple[int, int]:
    return await _count_rows(db, EmailOutbox, _old_mail(cutoff)), 0


async def _purge_mail(maker: async_sessionmaker, cutoff: datetime | None) -> CategoryResult:
    result = CategoryResult("mail")
    await purge_in_chunks(maker, EmailOutbox, _old_mail(cutoff), result)
    return result


async def _count_notifications(db: AsyncSession, cutoff: datetime | None) -> tuple[int, int]:
    return await _count_rows(db, Notification, _old_notifications(cutoff)), 0


async def _purge_notifications(
    maker: async_sessionmaker, cutoff: datetime | None,
) -> CategoryResult:
    result = CategoryResult("notifications")
    await purge_in_chunks(maker, Notification, _old_notifications(cutoff), result)
    return result


async def _count_imports(db: AsyncSession, cutoff: datetime | None) -> tuple[int, int]:
    where = _old_imports(cutoff)
    return (await _count_rows(db, ImportJob, where),
            await _count_unused_keys(db, ImportJob, ImportJob.file_key, where))


async def _purge_imports(maker: async_sessionmaker, cutoff: datetime | None) -> CategoryResult:
    result = CategoryResult("imports")
    await purge_in_chunks(maker, ImportJob, _old_imports(cutoff), result,
                          before=_chunk_keys(ImportJob, ImportJob.file_key),
                          still_used=keys_in_use)
    return result


async def _count_reports(db: AsyncSession, cutoff: datetime | None) -> tuple[int, int]:
    where = _old_reports(cutoff)
    return (await _count_rows(db, ReportRun, where),
            await _count_unused_keys(db, ReportRun, ReportRun.storage_key, where))


async def _purge_reports(maker: async_sessionmaker, cutoff: datetime | None) -> CategoryResult:
    result = CategoryResult("reports")
    await purge_in_chunks(maker, ReportRun, _old_reports(cutoff), result,
                          before=_chunk_keys(ReportRun, ReportRun.storage_key),
                          still_used=keys_in_use)
    return result


async def _count_label_runs(db: AsyncSession, cutoff: datetime | None) -> tuple[int, int]:
    return await _count_rows(db, LabelGenerationRun, _old_label_runs(cutoff)), 0


async def _unlink_generated_labels(
    session: AsyncSession, ids: list[uuid.UUID], _result: CategoryResult,
) -> Iterable[str]:
    """generated_labels.run_id is a NO ACTION reference to the run. The
    labels are the product and are never deleted: they just stop pointing at
    a run that no longer exists."""
    await session.execute(
        update(GeneratedLabel).where(GeneratedLabel.run_id.in_(ids)).values(run_id=None))
    return ()


async def _purge_label_runs(maker: async_sessionmaker, cutoff: datetime | None) -> CategoryResult:
    result = CategoryResult("label_runs")
    await purge_in_chunks(maker, LabelGenerationRun, _old_label_runs(cutoff), result,
                          before=_unlink_generated_labels)
    return result


async def _count_spec_lookups(db: AsyncSession, cutoff: datetime | None) -> tuple[int, int]:
    return await _count_rows(db, SpecLookupJob, _old_spec_lookups(cutoff)), 0


# spec_suggestions.job_id is ON DELETE SET NULL: the suggestions survive.
async def _purge_spec_lookups(maker: async_sessionmaker, cutoff: datetime | None) -> CategoryResult:
    result = CategoryResult("spec_lookups")
    await purge_in_chunks(maker, SpecLookupJob, _old_spec_lookups(cutoff), result)
    return result


async def _count_rule_logs(db: AsyncSession, cutoff: datetime | None) -> tuple[int, int]:
    return await _count_rows(db, StatusRuleExecution, _old_rule_logs(cutoff)), 0


async def _purge_rule_logs(maker: async_sessionmaker, cutoff: datetime | None) -> CategoryResult:
    result = CategoryResult("rule_logs")
    await purge_in_chunks(maker, StatusRuleExecution, _old_rule_logs(cutoff), result)
    return result


# ── deleted files ────────────────────────────────────────────────────

# Soft-deleted means deleted_at is set. A NULL deleted_at is never old.
def _old_attachments(cutoff: datetime) -> ColumnElement[bool]:
    return Attachment.deleted_at < cutoff


def _old_notes(cutoff: datetime) -> ColumnElement[bool]:
    return Note.deleted_at < cutoff


def _old_fonts(cutoff: datetime) -> ColumnElement[bool]:
    return LabelFont.deleted_at < cutoff


def _old_label_images(cutoff: datetime) -> ColumnElement[bool]:
    return LabelImage.deleted_at < cutoff


async def _count_attachments(db: AsyncSession, cutoff: datetime | None) -> tuple[int, int]:
    where = _old_attachments(cutoff)
    return (await _count_rows(db, Attachment, where),
            await _count_unused_keys(db, Attachment, Attachment.storage_key, where))


async def _unlink_report_runs(
    session: AsyncSession, ids: list[uuid.UUID], _result: CategoryResult,
) -> Iterable[str]:
    """report_runs.attachment_id is a NO ACTION reference. The run is history
    that stays (it keeps its own generated file); it just stops naming an
    attachment that no longer exists. Then the attachments' own objects are
    the candidates for deletion."""
    await session.execute(
        update(ReportRun).where(ReportRun.attachment_id.in_(ids))
        .values(attachment_id=None))
    return await _chunk_keys(Attachment, Attachment.storage_key)(session, ids, _result)


async def _purge_attachments(maker: async_sessionmaker, cutoff: datetime | None) -> CategoryResult:
    result = CategoryResult("attachments")
    await purge_in_chunks(maker, Attachment, _old_attachments(cutoff), result,
                          before=_unlink_report_runs, still_used=keys_in_use)
    return result


async def _count_notes(db: AsyncSession, cutoff: datetime | None) -> tuple[int, int]:
    return await _count_rows(db, Note, _old_notes(cutoff)), 0


async def _purge_notes(maker: async_sessionmaker, cutoff: datetime | None) -> CategoryResult:
    result = CategoryResult("notes")
    await purge_in_chunks(maker, Note, _old_notes(cutoff), result)
    return result


# Nothing else points at a font row: label templates name a font by its
# printer object name (see routes/labels.py _fonts_used_by), and that name is
# free to reuse once the font is deleted. Only another font row can share the
# stored object.
async def _count_fonts(db: AsyncSession, cutoff: datetime | None) -> tuple[int, int]:
    where = _old_fonts(cutoff)
    return (await _count_rows(db, LabelFont, where),
            await _count_unused_keys(db, LabelFont, LabelFont.storage_key, where))


async def _purge_fonts(maker: async_sessionmaker, cutoff: datetime | None) -> CategoryResult:
    result = CategoryResult("label_fonts")
    await purge_in_chunks(maker, LabelFont, _old_fonts(cutoff), result,
                          before=_chunk_keys(LabelFont, LabelFont.storage_key),
                          still_used=keys_in_use)
    return result


# Nothing points at a label image row either: a badge design names its
# library image by id inside the design JSON, and a deleted one already
# prints as no picture there (routes/labels.py _library_key). Its object
# stays while another row (another library image, an avatar, a logo) uses
# the same key.
async def _count_label_images(db: AsyncSession, cutoff: datetime | None) -> tuple[int, int]:
    where = _old_label_images(cutoff)
    return (await _count_rows(db, LabelImage, where),
            await _count_unused_keys(db, LabelImage, LabelImage.storage_key, where))


async def _purge_label_images(
    maker: async_sessionmaker, cutoff: datetime | None,
) -> CategoryResult:
    result = CategoryResult("label_images")
    await purge_in_chunks(maker, LabelImage, _old_label_images(cutoff), result,
                          before=_chunk_keys(LabelImage, LabelImage.storage_key),
                          still_used=keys_in_use)
    return result


async def _count_learn_sessions(db: AsyncSession, _cutoff: datetime | None) -> tuple[int, int]:
    return await _count_rows(db, LearningSession, _dead_learn_sessions()), 0


async def _purge_learn_sessions(
    maker: async_sessionmaker, _cutoff: datetime | None,
) -> CategoryResult:
    result = CategoryResult("learn_sessions")
    await purge_in_chunks(maker, LearningSession, _dead_learn_sessions(), result)
    return result


# ── the registry ─────────────────────────────────────────────────────

# Ordered.
GROUPS: dict[str, Group] = {g.key: g for g in (
    Group(
        key="signin", label="Sign-in leftovers",
        description="Sign-in records that have expired or been used up and can never "
                    "be used again.",
        needs_age=False,
        categories=(
            Category(
                key="sessions", label="Expired sessions",
                description="Portal and kiosk sessions past their expiry. Rotated or "
                            "revoked sessions still inside their lifetime stay, because "
                            "refresh-token reuse detection needs them.",
                count=_count_sessions, purge=_purge_sessions),
            Category(
                key="reset_links", label="Used or expired password-reset links",
                description="Password-reset links that were already used or have passed "
                            "their expiry.",
                count=_count_reset_links, purge=_purge_reset_links),
            Category(
                key="trusted_browsers", label="Expired or revoked trusted browsers",
                description="Remembered browsers whose trust has expired or was revoked, "
                            "so they ask for a two-factor code again anyway.",
                count=_count_trusted_browsers, purge=_purge_trusted_browsers),
            Category(
                key="learn_sessions", label="Expired or revoked learn sessions",
                description="Learn site sign-ins (a worker's learning code or link) that "
                            "have expired or were ended when their code was replaced or "
                            "revoked. Sign-offs never depend on them.",
                count=_count_learn_sessions, purge=_purge_learn_sessions, app="learn"),
        )),
    Group(
        key="history", label="Old history",
        description="Finished work and old records past the age you choose.",
        needs_age=True,
        categories=(
            Category(
                key="mail", label="Sent, failed and skipped mail",
                description="Outgoing email that is done: sent, failed for good, or skipped "
                            "because no mail server is set up. Queued and sending mail stays.",
                count=_count_mail, purge=_purge_mail),
            Category(
                key="notifications", label="Read or hidden notifications",
                description="Inbox items someone already read or hid. Unread items, "
                            "approval requests still waiting for an answer and password "
                            "expiry reminders for a password that has not expired yet stay.",
                count=_count_notifications, purge=_purge_notifications),
            Category(
                key="imports", label="Finished import jobs",
                description="Completed, failed and canceled imports, with the file that was "
                            "uploaded. Their result reports go too, so a finished From-To "
                            "import can no longer be downloaded or have its review rows "
                            "reprocessed. A From-To file that was checked but not imported yet, "
                            "move drafts that failed, and the file check a draft still uses, "
                            "stay. A file another job still uses stays.",
                count=_count_imports, purge=_purge_imports),
            Category(
                key="reports", label="Report runs",
                description="Finished report runs and their generated file. A file that is "
                            "also a move's attachment stays; only the run record goes. Old inbox "
                            "notifications for a purged run no longer open it.",
                count=_count_reports, purge=_purge_reports),
            Category(
                key="label_runs", label="Label generation runs",
                description="Finished label generation runs. The labels they made all stay; "
                            "they just no longer name the run. Old inbox notifications for a purged "
                            "run no longer open it.",
                count=_count_label_runs, purge=_purge_label_runs),
            Category(
                key="spec_lookups", label="Finished spec lookups",
                description="Finished spec lookup jobs. Their suggestions stay. The AI spec "
                            "lookup page's month totals and last error only count jobs "
                            "that are still here.",
                count=_count_spec_lookups, purge=_purge_spec_lookups),
            Category(
                key="rule_logs", label="Status rule run logs",
                description="The log of each time a status rule ran, including failed scans. "
                            "The rules themselves and the audit log stay.",
                count=_count_rule_logs, purge=_purge_rule_logs),
        )),
    Group(
        key="deleted", label="Deleted files",
        description="Files, notes, fonts and label images that were deleted and are past "
                    "the age you choose, along with their stored copies.",
        needs_age=True,
        categories=(
            Category(
                key="attachments", label="Deleted files",
                description="Files and photos that were deleted from a record, with the stored "
                            "copy. A report run that pointed at one stays, it just no longer "
                            "links to the file. A copy that a report run, a profile photo or a "
                            "logo still uses stays.",
                count=_count_attachments, purge=_purge_attachments),
            Category(
                key="notes", label="Deleted notes",
                description="Notes that were deleted from a record.",
                count=_count_notes, purge=_purge_notes),
            Category(
                key="label_fonts", label="Deleted label fonts",
                description="Label fonts that were removed from the font library, with the "
                            "stored font file. A file another font in the library still "
                            "uses stays.",
                count=_count_fonts, purge=_purge_fonts),
            Category(
                key="label_images", label="Deleted label images",
                description="Pictures that were removed from the label image library, with "
                            "the stored picture. A badge template that still names one already "
                            "prints no picture in its place. A picture something else still "
                            "uses stays.",
                count=_count_label_images, purge=_purge_label_images),
        )),
)}


def validate_age(older_than_days: int | None) -> int:
    if (older_than_days is None
            or not MIN_AGE_DAYS <= older_than_days <= MAX_AGE_DAYS):
        raise CleanupError("invalid_age")
    return older_than_days


async def preview(db: AsyncSession, older_than_days: int) -> list[dict]:
    """Every group's categories with what a run would remove right now.
    Counts only, never row data."""
    cutoff = await cutoff_for(db, older_than_days)
    out = []
    for group in GROUPS.values():
        categories = []
        for category in live_categories(group):
            rows, files = await category.count(db, cutoff if group.needs_age else None)
            categories.append({
                "key": category.key, "label": category.label,
                "description": category.description, "rows": rows, "files": files})
        out.append({
            "key": group.key, "label": group.label, "description": group.description,
            "needs_age": group.needs_age, "categories": categories})
    return out


async def run(
    maker: async_sessionmaker, group_key: str, category_keys: list[str],
    older_than_days: int | None,
) -> list[CategoryResult]:
    """Purge the chosen categories of one group, in the group's own order.

    Raises CleanupError for an unknown group/category (an empty list
    included) or a bad age, before anything is deleted. If a purge fails
    partway it raises CleanupFailed, whose `results` are the counts already
    committed; earlier chunks and categories stay deleted."""
    group = GROUPS.get(group_key)
    if group is None:
        raise CleanupError("unknown_category")
    # the age is checked first: it is the cheaper mistake to fix, and it keeps
    # the answer the same while a group's categories are still being added
    cutoff = None
    if group.needs_age:
        days = validate_age(older_than_days)
        async with maker() as session:
            cutoff = await cutoff_for(session, days)
    chosen = set(category_keys)
    categories = live_categories(group)
    if not chosen or not chosen <= {c.key for c in categories}:
        raise CleanupError("unknown_category")
    results: list[CategoryResult] = []
    try:
        for category in categories:
            if category.key in chosen:
                results.append(await category.purge(maker, cutoff))
    except Exception as exc:
        partial = getattr(exc, "partial_result", None)
        if partial is not None:
            results.append(partial)
        raise CleanupFailed(results, exc) from exc
    return results
