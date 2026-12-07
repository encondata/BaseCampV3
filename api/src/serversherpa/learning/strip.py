"""The Learning strip (`serversherpa learning-strip`) and the "ran Learning"
record.

An environment deployed with Learning off from a copy of another
environment's database (a snapshot restore, Reset, Restore backup) would
carry that environment's Learning data. `ss-stack up` runs the strip after
`migrate`, before any app starts, so Learning shows nowhere and sends
nothing. `strip()` deletes every Learning record in the caller's
transaction and commits nothing: the CLI commits once, after it returns,
so a failure part-way leaves every row.

It keeps what migrations give every environment (the `learning_admin` role
and its permissions, the seeded `learning_compliance` definition), people
and their roles, and anything it can't tie to Learning. It never touches
object storage: the keys it collects go into one wiki `purge` job, queued
in the same transaction, which the wiki worker runs once the app is up.

The `learning_ran` record lists the API addresses that ran Learning: every
API start with Learning on, and every Learning sweep, adds its own. The
CLI refuses to strip an environment the record names, so a hand-edited
`.env` can't delete live Learning data; a copy of demo carries demo's
address, not its own."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field

from sqlalchemy import and_, delete, false, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.config import get_settings
from serversherpa.db.models import (
    Attachment,
    AuditLog,
    EmailOutbox,
    Notification,
    NotificationHeld,
    NotificationLog,
    NotificationWatch,
    PushOutbox,
    ReportDefinition,
    ReportRun,
    SystemConfig,
    UserAccount,
    WikiComment,
    WikiFavorite,
    WikiFile,
    WikiFileVersion,
    WikiGrant,
    WikiHelpLink,
    WikiJob,
    WikiNode,
    WikiPage,
    WikiPageAsset,
    WikiPageVersion,
    WikiPageView,
    WikiReview,
    WikiShareLink,
    WikiSpace,
    WikiTemplate,
    WorkerCertification,
)
from serversherpa.learning import LEARNING_SPACE_KEY
from serversherpa.learning.models import (
    LearningAssignment,
    LearningCode,
    LearningDocument,
    LearningDocumentVersion,
    LearningEmailLog,
    LearningInviteSchedule,
    LearningOverride,
    LearningPacket,
    LearningPacketItem,
    LearningQuizAttempt,
    LearningQuizQuestion,
    LearningRule,
    LearningSession,
    LearningSignoff,
    LearningTranslation,
)
from serversherpa.learning.settings import SECTION as LEARNING_SETTINGS_SECTION
from serversherpa.mail.outbox import LEARNING_TEMPLATES
from serversherpa.notifications.kinds import KINDS, LEARNING_CATEGORY
from serversherpa.notifications.summary import TEMPLATE as SUMMARY_TEMPLATE
from serversherpa.wiki.files import enqueue
from serversherpa.wiki.trash import storage_keys

logger = logging.getLogger(__name__)

RAN_SECTION = "learning_ran"
REPORT_TYPE = "learning_compliance"
# a summary email not yet sent that bundles Learning items goes; a sent one stays
UNSENT = ("queued", "sending")

# the 15 Learning tables, children before parents
LEARNING_TABLES = (
    LearningQuizAttempt, LearningEmailLog, LearningSignoff, LearningAssignment, LearningSession,
    LearningCode, LearningOverride, LearningInviteSchedule, LearningRule, LearningPacketItem,
    LearningPacket, LearningTranslation, LearningQuizQuestion, LearningDocumentVersion,
    LearningDocument,
)
# a person's own Learning notification switch, inside user_accounts.ui_prefs
SWITCH_PATH = ("notif", "switches", LEARNING_CATEGORY)
# the keys a kiosk clock-in's audit row records about a Learning override
CLOCK_IN_KEYS = ("learning_override_id", "learning_override_rejected")


class StripBlocked(Exception):
    """A Learning wiki node has a child in another space: deleting the
    Learning node would cascade-delete content outside Learning."""


@dataclass
class StripResult:
    # rows removed, in delete order, by table (and audit_log's key removal)
    counts: dict[str, int] = field(default_factory=dict)
    # the object keys queued for deletion in the one purge job
    purge_keys: list[str] = field(default_factory=list)


# ── the "ran Learning" record ────────────────────────────────────────


def normalize_url(url: str) -> str:
    return url.strip().rstrip("/").lower()


# Insert the record, or append the address when it isn't listed yet; a
# listed address writes nothing. One statement, so the API and the worker
# can't lose each other's address.
_RECORD_RAN = text("""
    INSERT INTO system_config (section, data)
    VALUES (:section, jsonb_build_object('api_base_urls', jsonb_build_array(CAST(:url AS text))))
    ON CONFLICT (section) DO UPDATE
       SET data = jsonb_set(system_config.data, '{api_base_urls}',
                            COALESCE(system_config.data -> 'api_base_urls', CAST('[]' AS jsonb))
                            || jsonb_build_array(CAST(:url AS text))),
           updated_at = now()
     WHERE NOT COALESCE(system_config.data -> 'api_base_urls', CAST('[]' AS jsonb))
               @> jsonb_build_array(CAST(:url AS text))
""")


async def record_ran(db: AsyncSession, api_base_url: str) -> None:
    """Add this address to the record (idempotent). Doesn't commit."""
    await db.execute(_RECORD_RAN, {"section": RAN_SECTION, "url": normalize_url(api_base_url)})


async def remember_learning_ran(maker) -> None:
    """Record that Learning ran at this environment's address, in a session
    of its own. Never raises: a failure is logged (the class only, since a
    database error's text can carry parameters) and start-up carries on."""
    try:
        async with maker() as db:
            await record_ran(db, get_settings().api_base_url)
            await db.commit()
    except Exception as exc:  # noqa: BLE001 — recording must never block start-up
        logger.warning("could not record that Learning ran here (%s)", type(exc).__name__)


async def ran_here(db: AsyncSession, api_base_url: str) -> bool:
    """Whether the record names this address."""
    data = await db.scalar(select(SystemConfig.data).where(SystemConfig.section == RAN_SECTION))
    urls = (data or {}).get("api_base_urls") or []
    return normalize_url(api_base_url) in {normalize_url(u) for u in urls if isinstance(u, str)}


# ── the strip ────────────────────────────────────────────────────────


@dataclass
class _Ids:
    """What the strip deletes, collected before anything is deleted."""
    space_id: uuid.UUID | None
    nodes: list[uuid.UUID]
    file_versions: list[uuid.UUID] = field(default_factory=list)
    jobs: list[uuid.UUID] = field(default_factory=list)
    export_jobs: list[uuid.UUID] = field(default_factory=list)
    comments: list[uuid.UUID] = field(default_factory=list)
    reviews: list[uuid.UUID] = field(default_factory=list)
    share_links: list[uuid.UUID] = field(default_factory=list)
    help_links: list[uuid.UUID] = field(default_factory=list)
    templates: list[uuid.UUID] = field(default_factory=list)
    watches: list[uuid.UUID] = field(default_factory=list)
    definitions: list[uuid.UUID] = field(default_factory=list)
    runs: list[uuid.UUID] = field(default_factory=list)
    run_attachments: list[uuid.UUID] = field(default_factory=list)
    notices: list[uuid.UUID] = field(default_factory=list)
    outbox: list[uuid.UUID] = field(default_factory=list)
    purge_keys: set[str] = field(default_factory=set)


def _learning_kinds() -> list[str]:
    """The notification kinds in the Learning category (read on each call)."""
    return sorted(k for k, info in KINDS.items() if info.category == LEARNING_CATEGORY)


def _strs(ids) -> list[str]:
    return [str(i) for i in ids]


def _is_space(column, space_id: uuid.UUID | None):
    """`column = S`, and never true without a Learning space (a bare
    `= NULL` would read as IS NULL and match every row without a space)."""
    return column == space_id if space_id is not None else false()


async def _ids(db: AsyncSession, stmt) -> list:
    return list(await db.scalars(stmt))


async def _delete(db: AsyncSession, model, *where) -> int:
    stmt = delete(model)
    if where:
        stmt = stmt.where(*where)
    result = await db.execute(stmt.execution_options(synchronize_session=False))
    return result.rowcount


# Stage 1: the Learning space, its nodes (trashed ones included), the guard.
async def _lookup(db: AsyncSession) -> _Ids:
    space_id = await db.scalar(select(WikiSpace.id).where(WikiSpace.key == LEARNING_SPACE_KEY))
    if space_id is None:
        return _Ids(space_id=None, nodes=[])
    nodes = await _ids(db, select(WikiNode.id).where(WikiNode.space_id == space_id))
    stray = await db.scalar(select(func.count()).select_from(WikiNode).where(
        WikiNode.parent_id.in_(nodes), WikiNode.space_id != space_id))
    if stray:
        raise StripBlocked(f"{stray} node(s) in another space sit under a Learning node")
    return _Ids(space_id=space_id, nodes=nodes)


# Stage 2: every id and stored key, before anything is deleted.
async def _collect(db: AsyncSession, ids: _Ids) -> None:
    node_strs = _strs(ids.nodes)
    ids.file_versions = await _ids(db, select(WikiFileVersion.id).where(
        WikiFileVersion.node_id.in_(ids.nodes)))
    ids.purge_keys.update(await storage_keys(db, ids.nodes))

    names_learning = or_(
        WikiJob.payload["node_id"].astext.in_(node_strs),
        WikiJob.payload["space_key"].astext == LEARNING_SPACE_KEY,
        _is_space(WikiJob.payload["space_id"].astext,
                  str(ids.space_id) if ids.space_id else None))
    for job_id, kind, result in (await db.execute(
            select(WikiJob.id, WikiJob.kind, WikiJob.result).where(or_(
                WikiJob.node_id.in_(ids.nodes),
                WikiJob.file_version_id.in_(ids.file_versions),
                and_(WikiJob.kind == "export", names_learning))))).all():
        ids.jobs.append(job_id)
        if kind == "export":
            ids.export_jobs.append(job_id)
            key = result.get("key") if isinstance(result, dict) else None
            if isinstance(key, str) and key:
                ids.purge_keys.add(key)

    ids.comments = await _ids(db, select(WikiComment.id).where(
        WikiComment.node_id.in_(ids.nodes)))
    ids.reviews = await _ids(db, select(WikiReview.id).where(WikiReview.node_id.in_(ids.nodes)))
    ids.share_links = await _ids(db, select(WikiShareLink.id).where(
        WikiShareLink.node_id.in_(ids.nodes)))
    ids.help_links = await _ids(db, select(WikiHelpLink.id).where(
        WikiHelpLink.node_id.in_(ids.nodes)))
    ids.templates = await _ids(db, select(WikiTemplate.id).where(
        _is_space(WikiTemplate.space_id, ids.space_id)))
    ids.watches = await _ids(db, select(NotificationWatch.id).where(or_(
        _is_space(NotificationWatch.wiki_space_id, ids.space_id),
        NotificationWatch.wiki_node_id.in_(ids.nodes))))

    ids.definitions = await _ids(db, select(ReportDefinition.id).where(
        ReportDefinition.report_type == REPORT_TYPE))
    for run_id, storage_key, attachment_id in (await db.execute(
            select(ReportRun.id, ReportRun.storage_key, ReportRun.attachment_id).where(or_(
                ReportRun.report_type == REPORT_TYPE,
                ReportRun.definition_id.in_(ids.definitions))))).all():
        ids.runs.append(run_id)
        if storage_key:
            ids.purge_keys.add(storage_key)
        if attachment_id is not None:
            ids.run_attachments.append(attachment_id)
    ids.purge_keys.update(k for k in await db.scalars(select(Attachment.storage_key).where(
        Attachment.id.in_(ids.run_attachments))) if k)

    learning_kinds = _learning_kinds()
    ids.notices = await _ids(db, select(Notification.id).where(or_(
        Notification.kind.in_(learning_kinds),
        and_(Notification.kind.startswith("wiki_", autoescape=True), or_(
            Notification.payload["space_key"].astext == LEARNING_SPACE_KEY,
            Notification.payload["node_id"].astext.in_(node_strs))),
        and_(Notification.kind.in_(("wiki_export_ready", "wiki_export_failed")),
             Notification.payload["job_id"].astext.in_(_strs(ids.export_jobs))),
        and_(Notification.kind.in_(("report_ready", "report_failed")),
             Notification.payload["run_id"].astext.in_(_strs(ids.runs))))))
    bundles_learning = select(NotificationLog.outbox_id).where(
        NotificationLog.category == LEARNING_CATEGORY, NotificationLog.outbox_id.is_not(None))
    ids.outbox = await _ids(db, select(EmailOutbox.id).where(or_(
        EmailOutbox.template.in_(sorted(LEARNING_TEMPLATES)),
        EmailOutbox.kind.in_(learning_kinds),
        EmailOutbox.notification_id.in_(ids.notices),
        and_(EmailOutbox.template == SUMMARY_TEMPLATE, EmailOutbox.status.in_(UNSENT),
             EmailOutbox.id.in_(bundles_learning)))))


# Stage 3: the Delivery log, then held summary items.
async def _delete_delivery_log(db: AsyncSession, ids: _Ids) -> dict[str, int]:
    log = await _delete(db, NotificationLog, or_(
        NotificationLog.notification_id.in_(ids.notices),
        NotificationLog.outbox_id.in_(ids.outbox),
        NotificationLog.category == LEARNING_CATEGORY,
        NotificationLog.kind.in_(sorted({*_learning_kinds(), *LEARNING_TEMPLATES}))))
    held = await _delete(db, NotificationHeld, or_(
        NotificationHeld.category == LEARNING_CATEGORY,
        NotificationHeld.notification_id.in_(ids.notices)))
    return {"notification_log": log, "notification_held": held}


# Stage 4: outbox rows, then inbox notices (their push rows go by cascade).
async def _delete_notices(db: AsyncSession, ids: _Ids) -> dict[str, int]:
    outbox = await _delete(db, EmailOutbox, EmailOutbox.id.in_(ids.outbox))
    push = await db.scalar(select(func.count()).select_from(PushOutbox).where(
        PushOutbox.notification_id.in_(ids.notices)))
    notices = await _delete(db, Notification, Notification.id.in_(ids.notices))
    return {"email_outbox": outbox, "push_outbox": push or 0, "notifications": notices}


# Stage 5: every row of the 15 Learning tables.
async def _delete_learning_tables(db: AsyncSession) -> dict[str, int]:
    return {model.__tablename__: await _delete(db, model) for model in LEARNING_TABLES}


# Stage 6: certifications a Learning sign-off wrote.
async def _delete_certifications(db: AsyncSession) -> dict[str, int]:
    return {"worker_certifications": await _delete(
        db, WorkerCertification, WorkerCertification.source == "learning")}


# Stage 7: Learning report runs, files attached from them, and the clones
# (the seeded system definition stays, as every environment has it).
async def _delete_reports(db: AsyncSession, ids: _Ids) -> dict[str, int]:
    runs = await _delete(db, ReportRun, ReportRun.id.in_(ids.runs))
    attachments = await _delete(db, Attachment, Attachment.id.in_(ids.run_attachments))
    definitions = await _delete(db, ReportDefinition, ReportDefinition.report_type == REPORT_TYPE,
                                ~ReportDefinition.is_system)
    return {"report_runs": runs, "attachments": attachments, "report_definitions": definitions}


# Stage 8: wiki jobs about Learning nodes, files and exports.
async def _delete_wiki_jobs(db: AsyncSession, ids: _Ids) -> dict[str, int]:
    return {"wiki_jobs": await _delete(db, WikiJob, WikiJob.id.in_(ids.jobs))}


# Stage 9: the Learning space and everything in it, each table explicitly
# so it gets a count.
async def _delete_wiki_rows(db: AsyncSession, ids: _Ids) -> dict[str, int]:
    counts: dict[str, int] = {}
    for model in (WikiPageView, WikiFavorite, WikiShareLink, WikiHelpLink, WikiReview,
                  WikiComment):
        counts[model.__tablename__] = await _delete(db, model, model.node_id.in_(ids.nodes))
    counts["notification_watches"] = await _delete(
        db, NotificationWatch, NotificationWatch.id.in_(ids.watches))
    for model in (WikiGrant, WikiTemplate):
        counts[model.__tablename__] = await _delete(db, model,
                                                    _is_space(model.space_id, ids.space_id))
    for model in (WikiPageAsset, WikiFileVersion, WikiFile, WikiPageVersion, WikiPage):
        counts[model.__tablename__] = await _delete(db, model, model.node_id.in_(ids.nodes))
    counts["wiki_nodes"] = await _delete(db, WikiNode, _is_space(WikiNode.space_id, ids.space_id))
    counts["wiki_spaces"] = await _delete(db, WikiSpace, _is_space(WikiSpace.id, ids.space_id))
    return counts


# Stage 10: Learning's settings section, and each person's Learning switch.
async def _clear_settings(db: AsyncSession) -> dict[str, int]:
    config = await _delete(db, SystemConfig, SystemConfig.section == LEARNING_SETTINGS_SECTION)
    switches = UserAccount.ui_prefs[SWITCH_PATH[:-1]]
    prefs = await db.execute(
        update(UserAccount)
        .where(switches.has_key(SWITCH_PATH[-1]))
        .values(ui_prefs=UserAccount.ui_prefs.delete_path(list(SWITCH_PATH)))
        .execution_options(synchronize_session=False))
    return {"system_config": config, "user_accounts.ui_prefs_cleaned": prefs.rowcount}


# Stage 11: audit rows about any of the above; clock-ins stay, without
# their Learning override keys.
async def _delete_audit(db: AsyncSession, ids: _Ids) -> dict[str, int]:
    node_strs = _strs(ids.nodes)
    space_str = str(ids.space_id) if ids.space_id is not None else None

    def about(entity_type: str, entity_ids) -> object:
        return and_(AuditLog.entity_type == entity_type, AuditLog.entity_id.in_(_strs(entity_ids)))

    removed = await _delete(db, AuditLog, or_(
        AuditLog.entity_type.startswith("learning_", autoescape=True),
        and_(AuditLog.entity_type == "system",
             AuditLog.entity_id == LEARNING_SETTINGS_SECTION),
        and_(AuditLog.entity_type == "auth", or_(
            AuditLog.action == "learning_code_failed",
            and_(AuditLog.action == "login_failed",
                 AuditLog.changes["via"].astext == "learning_override"))),
        and_(AuditLog.entity_type.in_(("wiki_space", "wiki_grant")),
             _is_space(AuditLog.entity_id, space_str)),
        and_(AuditLog.entity_type.in_(("wiki_node", "wiki_grant")),
             AuditLog.entity_id.in_(node_strs)),
        about("wiki_comment", ids.comments),
        about("wiki_review", ids.reviews),
        about("wiki_share_link", ids.share_links),
        about("wiki_help_link", ids.help_links),
        about("wiki_template", ids.templates),
        and_(AuditLog.entity_type == "wiki_watch", or_(
            AuditLog.entity_id.in_(_strs(ids.watches)),
            AuditLog.changes["node_id"].astext.in_(node_strs),
            _is_space(AuditLog.changes["space_id"].astext, space_str))),
        about("report_definition", ids.definitions),
        about("report_run", ids.runs)))

    changes = AuditLog.changes
    for key in CLOCK_IN_KEYS:
        changes = changes.delete_path([key])
    cleaned = await db.execute(
        update(AuditLog)
        .where(AuditLog.entity_type == "time_entry", AuditLog.action == "kiosk_clock_in",
               or_(*(AuditLog.changes.has_key(key) for key in CLOCK_IN_KEYS)))
        .values(changes=changes)
        .execution_options(synchronize_session=False))
    return {"audit_log": removed, "audit_log.kiosk_clock_in_cleaned": cleaned.rowcount}


# Stage 12: one purge job for every stored file the deleted rows named.
async def _queue_purge(db: AsyncSession, keys: set[str]) -> list[str]:
    keys_list = sorted(k for k in keys if k)
    if keys_list:
        await enqueue(db, "purge", payload={"keys": keys_list})
    return keys_list


async def strip(db: AsyncSession) -> StripResult:
    """Delete every Learning record and queue its stored files for
    deletion. Raises StripBlocked (before deleting anything) when a
    Learning node has a child in another space. Doesn't commit."""
    ids = await _lookup(db)
    await _collect(db, ids)
    counts: dict[str, int] = {}
    counts.update(await _delete_delivery_log(db, ids))
    counts.update(await _delete_notices(db, ids))
    counts.update(await _delete_learning_tables(db))
    counts.update(await _delete_certifications(db))
    counts.update(await _delete_reports(db, ids))
    counts.update(await _delete_wiki_jobs(db, ids))
    counts.update(await _delete_wiki_rows(db, ids))
    counts.update(await _clear_settings(db))
    counts.update(await _delete_audit(db, ids))
    return StripResult(counts=counts, purge_keys=await _queue_purge(db, ids.purge_keys))


def report_lines(result: StripResult) -> list[str]:
    """What the CLI prints: each table with rows removed, then the files."""
    removed = [(table, n) for table, n in result.counts.items() if n]
    if not removed and not result.purge_keys:
        return ["No Learning data to remove."]
    return ["Learning data removed:",
            *(f"  {table}: {n}" for table, n in removed),
            f"Stored files queued for deletion: {len(result.purge_keys)}"]
