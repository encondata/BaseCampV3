"""`serversherpa learning-strip`: an environment deployed with Learning off
from a copy of another environment's database loses every Learning record
the copy brought in, in one transaction, and keeps everything else. The
"ran Learning" record (system_config `learning_ran`) stops the strip where
Learning ran.

The data is built with Learning on: one row in every place the strip
deletes from, beside controls that must survive. Object storage is the
seed tests' dict and the render server the library tests' stand-in."""
import asyncio
import logging
import os
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, func, select, text
from starlette.testclient import TestClient
from typer.testing import CliRunner

from serversherpa import cli
from serversherpa.api.app import create_app
from serversherpa.config import get_settings
from serversherpa.db.engine import dispose_engine, get_sessionmaker
from serversherpa.db.models import (
    Attachment,
    AuditLog,
    Base,
    EmailOutbox,
    Initiative,
    Notification,
    NotificationHeld,
    NotificationLog,
    NotificationWatch,
    Person,
    PersonRole,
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
from serversherpa.learning import strip as strip_mod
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
from serversherpa.learning.seed import seed
from serversherpa.learning.strip import (
    RAN_SECTION,
    normalize_url,
    ran_here,
    record_ran,
    remember_learning_ran,
)
from serversherpa.wiki import tree
from serversherpa.wiki.spaces import create_space
from tests.conftest import LEARNING_OFF_APPS
from tests.test_learning_assign import _doc, _initiative, _packet, _publish, _signoff, _worker
from tests.test_learning_compliance_report import _migration_module
from tests.test_learning_library import renderer, service_token  # noqa: F401
from tests.test_learning_seed import cli_db, stored  # noqa: F401

runner = CliRunner()

COPY_URL = "https://api.copy.test"
LEARNING_ON_LINE = "Learning is on for this environment, so nothing was removed."
RAN_HERE_LINE = ("This environment ran Learning, so its Learning data stays. "
                 "Turn Learning back on in Sirdar.")
NOTHING_LINES = ["No Learning data to remove."]

# the 15 Learning tables, in the strip's delete order
LEARNING_MODELS = (
    LearningQuizAttempt, LearningEmailLog, LearningSignoff, LearningAssignment, LearningSession,
    LearningCode, LearningOverride, LearningInviteSchedule, LearningRule, LearningPacketItem,
    LearningPacket, LearningTranslation, LearningQuizQuestion, LearningDocumentVersion,
    LearningDocument,
)
# every count line a full strip prints, in order
REMOVED_ORDER = [
    "notification_log", "notification_held", "email_outbox", "push_outbox", "notifications",
    *(m.__tablename__ for m in LEARNING_MODELS),
    "worker_certifications", "report_runs", "attachments", "report_definitions", "wiki_jobs",
    "wiki_page_views", "wiki_favorites", "wiki_share_links", "wiki_help_links", "wiki_reviews",
    "wiki_comments", "notification_watches", "wiki_grants", "wiki_templates",
    "wiki_page_assets", "wiki_file_versions", "wiki_files", "wiki_page_versions", "wiki_pages",
    "wiki_nodes", "wiki_spaces", "system_config", "user_accounts.ui_prefs_cleaned",
    "audit_log", "audit_log.kiosk_clock_in_cleaned",
]
# every table the strip could touch, for the "nothing changed" snapshots
SNAPSHOT_TABLES = (
    "people", "person_roles", "user_accounts", "initiatives", "worker_certifications",
    "report_definitions", "report_runs", "attachments", "notifications", "push_outbox",
    "email_outbox", "notification_log", "notification_held", "notification_watches",
    "audit_log", "system_config", "wiki_spaces", "wiki_nodes", "wiki_pages",
    "wiki_page_versions", "wiki_files", "wiki_file_versions", "wiki_page_assets", "wiki_grants",
    "wiki_templates", "wiki_jobs", "wiki_comments", "wiki_reviews", "wiki_favorites",
    "wiki_share_links", "wiki_help_links", "wiki_page_views",
    *(m.__tablename__ for m in LEARNING_MODELS),
)


def _now() -> datetime:
    return datetime.now(UTC)


def _mail(template: str, person: Person, **extra) -> EmailOutbox:
    return EmailOutbox(template=template, to_address=person.email, person_id=person.id,
                       subject="Subject", html_body="<p>Body</p>", text_body="Body", **extra)


def _held(person: Person, kind: str, category: str, notification_id=None) -> NotificationHeld:
    return NotificationHeld(person_id=person.id, notification_id=notification_id, kind=kind,
                            category=category, reason="quiet_hours", held_at=_now())


def _audit(entity_type: str, entity_id, action: str, **changes) -> AuditLog:
    return AuditLog(entity_type=entity_type,
                    entity_id=str(entity_id) if entity_id is not None else None,
                    action=action, changes=changes)


async def _audit_ids(db) -> set:
    return set(await db.scalars(select(AuditLog.id)))


# ── the Learning data a copy brings in ───────────────────────────────


async def _learning(db) -> SimpleNamespace:
    """One row in every place the strip deletes from, built with Learning on."""
    await seed(db, actor_id=None)
    await db.commit()
    space = await db.scalar(select(WikiSpace).where(WikiSpace.key == "learning"))
    folder = await db.scalar(select(WikiNode).where(
        WikiNode.space_id == space.id, WikiNode.kind == "folder").order_by(WikiNode.title).limit(1))
    page = await db.scalar(select(WikiNode).where(
        WikiNode.space_id == space.id, WikiNode.kind == "page").order_by(WikiNode.title).limit(1))
    page_version = await db.scalar(select(WikiPageVersion.id).where(
        WikiPageVersion.node_id == page.id).limit(1))

    # people, an initiative, a document with an assignment and a sign-off
    worker = await _worker(db)
    admin = await _worker(db, "Ada", "Admin", "ada@test.example.com")
    db.add(UserAccount(person_id=admin.id, email=admin.email, ui_prefs={
        "theme": "dark",
        "notif": {"switches": {"learning": {"email": False}, "wiki": {"email": False}}}}))
    db.add_all([PersonRole(person_id=admin.id, role="staff"),
                PersonRole(person_id=admin.id, role="learning_admin")])
    move = await _initiative(db)
    doc = await _doc(db, "Site safety")
    version = await _publish(db, doc)
    await _packet(db, [doc], name="Site packet")
    await _signoff(db, worker, doc, version, initiative=move)
    assignment = LearningAssignment(person_id=worker.id, initiative_id=move.id,
                                    document_id=doc.id, version_id=version.id, source="manual")
    code = LearningCode(person_id=worker.id, initiative_id=move.id,
                        fingerprint=os.urandom(32), link_token_hash=uuid.uuid4().hex)
    override = LearningOverride(person_id=worker.id, admin_person_id=admin.id,
                                initiative_id=move.id, reason="no_phone", scope="punch",
                                local_day=_now().date(), outstanding=[])
    db.add_all([assignment, code, override])
    await db.flush()
    db.add_all([
        LearningSession(code_id=code.id, person_id=worker.id, token_hash=uuid.uuid4().hex,
                        expires_at=_now() + timedelta(hours=1)),
        LearningQuizAttempt(assignment_id=assignment.id, answers={"q": ["a"]},
                            score_percent=50, passed=False),
        LearningTranslation(version_id=version.id, language="es", title="Seguridad",
                            content_html="<p>Seguridad</p>"),
        LearningEmailLog(person_id=worker.id, initiative_id=move.id, code_id=code.id,
                         assignment_id=assignment.id, kind="invite"),
        LearningInviteSchedule(initiative_id=move.id),
    ])

    # wiki rows on Learning nodes and on the space
    file_node = await tree.create_node(db, space=space, parent=folder, kind="file",
                                       title="Handbook.docx", actor_id=None)
    file_version = WikiFileVersion(
        node_id=file_node.id, version_no=1, storage_key=f"wiki/{space.id}/handbook.docx",
        filename="Handbook.docx", content_type="application/octet-stream", size_bytes=10,
        preview_kind="pdf", preview_key=f"wiki/{space.id}/handbook-preview.pdf")
    db.add(file_version)
    await db.flush()
    trashed = await tree.create_node(db, space=space, parent=folder, kind="page",
                                     title="Old policy", actor_id=None)
    trashed.deleted_at, trashed.deleted_batch = _now(), uuid.uuid4()
    comment = WikiComment(node_id=page.id, thread_id=uuid.uuid4(), body={"type": "doc"},
                          author_id=admin.id)
    review = WikiReview(node_id=page.id, version_id=page_version, requested_by=admin.id)
    share = WikiShareLink(node_id=page.id, token_hash=uuid.uuid4().hex)
    help_link = WikiHelpLink(context="portal:/learning-strip-test", node_id=page.id)
    template = WikiTemplate(space_id=space.id, name="Policy", content_json={"type": "doc"})
    space_watch = NotificationWatch(person_id=admin.id, wiki_space_id=space.id)
    page_watch = NotificationWatch(person_id=worker.id, wiki_node_id=page.id)
    preview_job = WikiJob(kind="file_preview", file_version_id=file_version.id)
    # an export of a page that names it only in its payload, and one of the space
    node_export = WikiJob(kind="export", created_by=admin.id, status="done", payload={
        "requester": str(admin.id), "node_id": str(page.id), "format": "pdf",
        "title": page.title, "filename": "policy.pdf"},
        result={"key": f"wiki-exports/{uuid.uuid4()}.pdf", "filename": "policy.pdf"})
    space_export = WikiJob(kind="export", created_by=admin.id, status="done", payload={
        "requester": str(admin.id), "space_id": str(space.id), "space_key": "learning",
        "format": "zip", "title": "Learning", "filename": "learning.zip"},
        result={"key": f"wiki-exports/{uuid.uuid4()}.zip", "filename": "learning.zip"})
    db.add_all([
        WikiFile(node_id=file_node.id, current_version_id=file_version.id),
        WikiPageAsset(node_id=trashed.id, storage_key=f"wiki/{space.id}/old.png",
                      filename="old.png", content_type="image/png", size_bytes=1),
        comment, review, share, help_link, template, space_watch, page_watch, preview_job,
        node_export, space_export,
        WikiFavorite(person_id=admin.id, node_id=page.id),
        WikiPageView(node_id=page.id, person_id=admin.id, viewed_on=_now().date(), count=2),
    ])
    await db.flush()

    # notices and mail
    learning_notice = Notification(person_id=worker.id, kind="learning_overdue", title="Overdue")
    wiki_notice = Notification(person_id=admin.id, kind="wiki_comment", title="New comment",
                               payload={"node_id": str(page.id), "space_key": "learning",
                                        "event": "comment"})
    node_notice = Notification(person_id=admin.id, kind="wiki_update", title="Updated",
                               payload={"node_id": str(page.id), "event": "update"})
    export_notice = Notification(person_id=admin.id, kind="wiki_export_ready",
                                 title="Export ready",
                                 payload={"job_id": str(node_export.id), "event": "export_ready"})
    db.add_all([learning_notice, wiki_notice, node_notice, export_notice])
    await db.flush()
    push = PushOutbox(notification_id=learning_notice.id, person_id=worker.id, send_at=_now(),
                      reason="new", state="queued", message_type="notification")
    invite_mail = _mail("learning_invite", worker)
    notice_mail = _mail("notification", worker, kind="learning_overdue",
                        notification_id=learning_notice.id)
    wiki_mail = _mail("notification", admin, kind="wiki_comment", notification_id=wiki_notice.id)
    db.add_all([push, invite_mail, notice_mail, wiki_mail])
    await db.flush()
    logs = [
        NotificationLog(event="inbox_written", channel="inbox", notification_id=wiki_notice.id,
                        kind="wiki_comment", category="wiki"),
        NotificationLog(event="email_sent", channel="email", outbox_id=invite_mail.id),
        NotificationLog(event="inbox_written", channel="inbox", kind="learning_complete",
                        category="learning"),
        NotificationLog(event="email_queued", channel="email", kind="learning_reminder"),
    ]
    held = [_held(worker, "learning_overdue", "learning"),
            _held(admin, "wiki_comment", "wiki", notification_id=wiki_notice.id)]
    db.add_all([*logs, *held])

    # reports: the system definition (migration 0109's statement), a clone, runs
    migration = _migration_module()
    await db.execute(text(migration.INSERT_DEFINITION_SQL), {
        "name": migration.REPORT_DEFINITION_NAME, "description": migration.REPORT_DESCRIPTION,
        "report_type": migration.REPORT_TYPE, "options": migration.REPORT_DEFAULT_OPTIONS})
    system_def = await db.scalar(select(ReportDefinition).where(
        ReportDefinition.report_type == "learning_compliance", ReportDefinition.is_system))
    clone = ReportDefinition(name="Learning compliance (copy)",
                             report_type="learning_compliance",
                             options={"default_format": "pdf"}, created_by=admin.id)
    run_key = f"reports/{move.id}/{uuid.uuid4()}.xlsx"
    attachment = Attachment(entity_type="initiative", entity_id=move.id, kind="document",
                            storage_key=run_key, filename="compliance.xlsx",
                            content_type="application/octet-stream", size_bytes=1,
                            uploaded_by=admin.id)
    db.add_all([clone, attachment])
    await db.flush()
    run = ReportRun(definition_id=system_def.id, report_type="learning_compliance",
                    initiative_id=move.id, status="completed", requested_by=admin.id,
                    storage_key=run_key, attachment_id=attachment.id, filename="compliance.xlsx")
    clone_run = ReportRun(definition_id=clone.id, report_type="learning_compliance",
                          status="failed", requested_by=admin.id, error="boom")
    db.add_all([run, clone_run])
    await db.flush()
    report_notice = Notification(person_id=admin.id, kind="report_ready",
                                 title="Learning compliance is ready",
                                 payload={"run_id": str(run.id)})
    db.add(report_notice)

    # settings
    db.add_all([
        WorkerCertification(person_id=worker.id, name="Site safety", source="learning",
                            learning_initiative_id=move.id),
        SystemConfig(section="learning", data={"retention_days": 30}),
    ])
    await db.flush()

    # audit rows, one for each rule, and clock-ins carrying the override keys
    clock_in = _audit("time_entry", uuid.uuid4(), "kiosk_clock_in", person_id=str(worker.id),
                      via="session", learning_override_id=str(override.id))
    rejected = _audit("time_entry", uuid.uuid4(), "kiosk_clock_in", person_id=str(worker.id),
                      via="station_key", learning_override_rejected="expired")
    db.add_all([
        _audit("learning_document", doc.id, "create"),
        _audit("system", "learning", "update"),
        _audit("auth", "learn-code", "learning_code_failed", reason="no_match"),
        _audit("auth", "ada@test.example.com", "login_failed", via="learning_override"),
        _audit("wiki_space", space.id, "update"),
        _audit("wiki_grant", space.id, "replace"),
        _audit("wiki_node", page.id, "publish"),
        _audit("wiki_grant", page.id, "replace"),
        _audit("wiki_comment", comment.id, "create"),
        _audit("wiki_review", review.id, "submit", node_id=str(page.id)),
        _audit("wiki_share_link", share.id, "create", node_id=str(page.id)),
        _audit("wiki_help_link", help_link.id, "create"),
        _audit("wiki_template", template.id, "create"),
        _audit("wiki_watch", page_watch.id, "watch", node_id=str(page.id)),
        # watches already gone: only their changes name the page or the space
        _audit("wiki_watch", uuid.uuid4(), "unwatch", node_id=str(page.id), space_id=None),
        _audit("wiki_watch", uuid.uuid4(), "watch", space_id=str(space.id)),
        _audit("report_definition", system_def.id, "update"),
        _audit("report_definition", clone.id, "clone"),
        _audit("report_run", run.id, "create"),
        clock_in, rejected,
    ])
    await db.commit()

    node_ids = list(await db.scalars(select(WikiNode.id).where(WikiNode.space_id == space.id)))
    keys = set(await db.scalars(select(WikiPageAsset.storage_key).where(
        WikiPageAsset.node_id.in_(node_ids))))
    keys |= {file_version.storage_key, file_version.preview_key, node_export.result["key"],
             space_export.result["key"], run_key}
    return SimpleNamespace(
        space_id=space.id, node_ids=node_ids, admin_id=admin.id, keys=keys,
        system_def_id=system_def.id, clone_id=clone.id, run_ids=[run.id, clone_run.id],
        attachment_id=attachment.id, push_id=push.id,
        job_ids=[preview_job.id, node_export.id, space_export.id],
        watch_ids=[space_watch.id, page_watch.id],
        notice_ids=[learning_notice.id, wiki_notice.id, node_notice.id, export_notice.id,
                    report_notice.id],
        outbox_ids=[invite_mail.id, notice_mail.id, wiki_mail.id],
        log_ids=[row.id for row in logs], held_ids=[row.id for row in held],
        clock_in_ids=[clock_in.id, rejected.id])


# ── controls: none of these may change ───────────────────────────────


async def _controls(db) -> SimpleNamespace:
    carl = Person(first_name="Carl", last_name="Control", email="carl@test.example.com")
    db.add(carl)
    await db.flush()
    db.add(UserAccount(person_id=carl.id, email=carl.email,
                       ui_prefs={"notif": {"switches": {"wiki": {"push": False}}}}))
    db.add_all([PersonRole(person_id=carl.id, role="staff"),
                PersonRole(person_id=carl.id, role="learning_admin")])
    initiative = Initiative(name="Control move", initiative_type="move")
    db.add(initiative)
    await db.flush()
    ops = await create_space(db, key="ops-guides", name="Ops guides", default_access="internal",
                             actor_id=carl.id)
    ops_page = await tree.create_node(db, space=ops, parent=None, kind="page", title="Runbook",
                                      actor_id=carl.id)
    asset = WikiPageAsset(node_id=ops_page.id, storage_key=f"wiki/{ops.id}/diagram.png",
                          filename="diagram.png", content_type="image/png", size_bytes=1)
    comment = WikiComment(node_id=ops_page.id, thread_id=uuid.uuid4(), body={"type": "doc"},
                          author_id=carl.id)
    export = WikiJob(kind="export", node_id=ops_page.id, created_by=carl.id, status="done",
                     payload={"requester": str(carl.id), "node_id": str(ops_page.id),
                              "format": "pdf", "title": "Runbook", "filename": "runbook.pdf"},
                     result={"key": f"wiki-exports/{uuid.uuid4()}.pdf"})
    builtin = WikiTemplate(space_id=None, name="Meeting notes (test)",
                           content_json={"type": "doc"}, is_builtin=True)
    ops_watch = NotificationWatch(person_id=carl.id, wiki_space_id=ops.id)
    move_watch = NotificationWatch(person_id=carl.id, initiative_id=initiative.id)
    cert = WorkerCertification(person_id=carl.id, name="Forklift", source="manual")
    move_def = ReportDefinition(name="Move report (test)", report_type="move_report")
    db.add_all([asset, comment, export, builtin, ops_watch, move_watch, cert, move_def])
    await db.flush()
    move_run = ReportRun(definition_id=move_def.id, report_type="move_report",
                         initiative_id=initiative.id, status="completed", requested_by=carl.id,
                         storage_key=f"reports/{initiative.id}/{uuid.uuid4()}.pdf")
    db.add(move_run)
    await db.flush()
    report_notice = Notification(person_id=carl.id, kind="report_ready",
                                 title="Move report is ready", payload={"run_id": str(move_run.id)})
    wiki_notice = Notification(person_id=carl.id, kind="wiki_comment", title="New comment",
                               payload={"node_id": str(ops_page.id), "space_key": "ops-guides",
                                        "event": "comment"})
    db.add_all([report_notice, wiki_notice])
    await db.flush()
    push = PushOutbox(notification_id=wiki_notice.id, person_id=carl.id, send_at=_now(),
                      reason="new", state="queued", message_type="notification")
    mail = _mail("password_changed", carl)
    db.add_all([push, mail])
    await db.flush()
    log = NotificationLog(event="email_sent", channel="email", outbox_id=mail.id,
                          kind="password_changed")
    held = _held(carl, "wiki_comment", "wiki", notification_id=wiki_notice.id)
    clock_in = _audit("time_entry", uuid.uuid4(), "kiosk_clock_in", person_id=str(carl.id),
                      via="session")
    db.add_all([
        log, held, clock_in,
        _audit("system", "logging", "update"),
        _audit("auth", carl.email, "login_failed", via="password"),
        _audit("initiative", initiative.id, "create"),
        _audit("wiki_node", ops_page.id, "publish"),
        _audit("wiki_grant", ops.id, "replace"),
        _audit("wiki_comment", comment.id, "create"),
        _audit("wiki_watch", ops_watch.id, "watch", space_id=str(ops.id)),
        _audit("report_definition", move_def.id, "create"),
        _audit("report_run", move_run.id, "create"),
    ])
    await db.commit()
    return SimpleNamespace(
        carl_id=carl.id, keys={asset.storage_key, export.result["key"], move_run.storage_key},
        rows={
            WikiSpace: [ops.id], WikiNode: [ops_page.id], WikiPage: [ops_page.id],
            WikiPageAsset: [asset.id], WikiComment: [comment.id], WikiJob: [export.id],
            WikiTemplate: [builtin.id], NotificationWatch: [ops_watch.id, move_watch.id],
            WorkerCertification: [cert.id], ReportDefinition: [move_def.id],
            ReportRun: [move_run.id], Notification: [report_notice.id, wiki_notice.id],
            PushOutbox: [push.id], EmailOutbox: [mail.id], NotificationLog: [log.id],
            NotificationHeld: [held.id], Person: [carl.id], Initiative: [initiative.id],
        },
        clock_in_id=clock_in.id)


async def _everything(db) -> tuple[SimpleNamespace, SimpleNamespace, set, set]:
    """The Learning data, then the controls: (learning, controls, the
    Learning audit ids, the control audit ids)."""
    learning = await _learning(db)
    learning_audit = await _audit_ids(db) - set(learning.clock_in_ids)
    controls = await _controls(db)
    control_audit = await _audit_ids(db) - learning_audit - set(learning.clock_in_ids)
    return learning, controls, learning_audit, control_audit


async def _snapshot(db) -> dict:
    """Row counts of every table the strip could touch, plus the values it
    could rewrite."""
    out = {name: await db.scalar(select(func.count()).select_from(Base.metadata.tables[name]))
           for name in SNAPSHOT_TABLES}
    out["ui_prefs"] = sorted(str(p) for p in await db.scalars(select(UserAccount.ui_prefs)))
    out["clock_ins"] = sorted(str(c) for c in await db.scalars(select(AuditLog.changes).where(
        AuditLog.action == "kiosk_clock_in")))
    return out


def _count(model, *where):
    return select(func.count()).select_from(model).where(*where)


async def _learning_left(db, b: SimpleNamespace, learning_audit: set) -> dict[str, int]:
    """How many rows are left in each place the strip deletes from."""
    nodes = b.node_ids
    queries = {
        **{m.__tablename__: _count(m) for m in LEARNING_MODELS},
        "wiki_spaces": _count(WikiSpace, WikiSpace.id == b.space_id),
        "wiki_nodes": _count(WikiNode, WikiNode.id.in_(nodes)),
        "wiki_grants": _count(WikiGrant, WikiGrant.space_id == b.space_id),
        "wiki_templates": _count(WikiTemplate, WikiTemplate.space_id == b.space_id),
        **{m.__tablename__: _count(m, m.node_id.in_(nodes)) for m in (
            WikiPage, WikiPageVersion, WikiFile, WikiFileVersion, WikiPageAsset, WikiComment,
            WikiReview, WikiFavorite, WikiShareLink, WikiHelpLink, WikiPageView)},
        "wiki_jobs": _count(WikiJob, WikiJob.id.in_(b.job_ids)),
        "notification_watches": _count(NotificationWatch, NotificationWatch.id.in_(b.watch_ids)),
        "notifications": _count(Notification, Notification.id.in_(b.notice_ids)),
        "push_outbox": _count(PushOutbox, PushOutbox.id == b.push_id),
        "email_outbox": _count(EmailOutbox, EmailOutbox.id.in_(b.outbox_ids)),
        "notification_log": _count(NotificationLog, NotificationLog.id.in_(b.log_ids)),
        "notification_held": _count(NotificationHeld, NotificationHeld.id.in_(b.held_ids)),
        "worker_certifications": _count(WorkerCertification,
                                        WorkerCertification.source == "learning"),
        "report_definitions": _count(ReportDefinition, ReportDefinition.id == b.clone_id),
        "report_runs": _count(ReportRun, ReportRun.id.in_(b.run_ids)),
        "attachments": _count(Attachment, Attachment.id == b.attachment_id),
        "system_config": _count(SystemConfig, SystemConfig.section == "learning"),
        "audit_log": _count(AuditLog, AuditLog.id.in_(learning_audit)),
    }
    out = {name: await db.scalar(q) for name, q in queries.items()}
    prefs = await db.scalar(select(UserAccount.ui_prefs).where(UserAccount.person_id == b.admin_id))
    out["learning switch"] = int("learning" in prefs["notif"]["switches"])
    return out


async def _controls_left(db, c: SimpleNamespace) -> dict[str, int]:
    return {model.__tablename__: await db.scalar(_count(model, model.id.in_(ids)))
            if hasattr(model, "id") else
            await db.scalar(_count(model, model.node_id.in_(ids)))
            for model, ids in c.rows.items()}


def _run(cli_sessionmaker, work):
    """Run `work(db)` on the CLI's own unpooled engine, outside pytest's loop."""
    async def go():
        async with cli_sessionmaker()() as db:
            return await work(db)
    return asyncio.run(go())


@pytest.fixture
def go_copy(apps_env, monkeypatch):
    """Turn this environment into the Learning-off copy at COPY_URL."""
    def go() -> None:
        apps_env(LEARNING_OFF_APPS)
        monkeypatch.setenv("SS_API_BASE_URL", COPY_URL)
        get_settings.cache_clear()
    return go


# ── the strip ────────────────────────────────────────────────────────


async def test_strip_removes_every_learning_record_and_keeps_the_rest(
        db, renderer, go_copy):  # noqa: F811
    learning, controls, learning_audit, control_audit = await _everything(db)
    before = await _learning_left(db, learning, learning_audit)
    assert all(before.values()), before          # the build reached every place
    controls_before = await _controls_left(db, controls)
    assert all(controls_before.values()), controls_before
    people = await db.scalar(_count(Person))
    roles = sorted((r.person_id, r.role) for r in await db.scalars(select(PersonRole)))
    go_copy()

    lines, code = await cli._learning_strip()

    assert code == 0
    assert lines[0] == "Learning data removed:"
    counts = dict(line.strip().split(": ") for line in lines[1:-1])
    assert list(counts) == REMOVED_ORDER
    assert all(line.startswith("  ") and int(n) > 0
               for line, n in zip(lines[1:-1], counts.values(), strict=True))
    assert {name: counts[name] for name in (
        "notification_log", "notification_held", "email_outbox", "push_outbox",
        "notifications", "worker_certifications", "report_runs", "attachments",
        "report_definitions", "wiki_jobs", "notification_watches", "wiki_templates",
        "wiki_spaces", "system_config", "user_accounts.ui_prefs_cleaned",
        "audit_log.kiosk_clock_in_cleaned")} == {
        "notification_log": "4", "notification_held": "2", "email_outbox": "3",
        "push_outbox": "1", "notifications": "5", "worker_certifications": "1",
        "report_runs": "2", "attachments": "1", "report_definitions": "1", "wiki_jobs": "3",
        "notification_watches": "2", "wiki_templates": "1", "wiki_spaces": "1",
        "system_config": "1", "user_accounts.ui_prefs_cleaned": "1",
        "audit_log.kiosk_clock_in_cleaned": "2"}
    assert lines[-1] == f"Stored files queued for deletion: {len(learning.keys)}"

    # every Learning row is gone
    assert await _learning_left(db, learning, learning_audit) == dict.fromkeys(before, 0)
    # every control is still there, unchanged
    assert await _controls_left(db, controls) == controls_before
    assert await db.scalar(_count(Person)) == people
    assert sorted((r.person_id, r.role) for r in await db.scalars(
        select(PersonRole).execution_options(populate_existing=True))) == roles
    assert await db.scalar(_count(ReportDefinition,
                                  ReportDefinition.id == learning.system_def_id)) == 1
    prefs = {pid: p for pid, p in await db.execute(select(UserAccount.person_id,
                                                          UserAccount.ui_prefs))}
    assert prefs[learning.admin_id] == {"theme": "dark",
                                        "notif": {"switches": {"wiki": {"email": False}}}}
    assert prefs[controls.carl_id] == {"notif": {"switches": {"wiki": {"push": False}}}}
    assert await _audit_ids(db) == control_audit | set(learning.clock_in_ids)

    # the clock-ins stay, without their Learning keys
    changes = dict((await db.execute(select(AuditLog.id, AuditLog.changes).where(
        AuditLog.action == "kiosk_clock_in"))).all())
    assert {k for i in learning.clock_in_ids for k in changes[i]} == {"person_id", "via"}
    assert set(changes[controls.clock_in_id]) == {"person_id", "via"}

    # one purge job, for every Learning file and nothing else
    purges = list(await db.scalars(select(WikiJob).where(WikiJob.kind == "purge")))
    assert len(purges) == 1
    assert purges[0].payload["keys"] == sorted(learning.keys)
    assert not set(purges[0].payload["keys"]) & controls.keys


async def test_a_second_strip_deletes_nothing(db, renderer, go_copy):  # noqa: F811
    await _everything(db)
    go_copy()
    lines, code = await cli._learning_strip()
    assert code == 0 and lines[0] == "Learning data removed:"
    after_first = await _snapshot(db)

    assert await cli._learning_strip() == (NOTHING_LINES, 0)
    assert await _snapshot(db) == after_first
    assert await db.scalar(_count(WikiJob, WikiJob.kind == "purge")) == 1


async def test_an_empty_database_has_nothing_to_strip(db, go_copy):
    controls = await _controls(db)
    before = await _snapshot(db)
    controls_before = await _controls_left(db, controls)
    go_copy()

    assert await cli._learning_strip() == (NOTHING_LINES, 0)
    assert await _snapshot(db) == before
    assert await _controls_left(db, controls) == controls_before
    assert await db.scalar(_count(WikiJob, WikiJob.kind == "purge")) == 0


async def test_a_queued_summary_that_bundles_learning_items_goes(db, go_copy):
    """A summary email not yet sent that bundles Learning items would still
    go out: the strip removes it. A sent one stays (it went out while
    Learning was on), and so does a queued one with no Learning items."""
    person = Person(first_name="Pat", last_name="Tester", email="pat@test.example.com")
    db.add(person)
    await db.flush()
    queued = _mail("notification_summary", person)
    sending = _mail("notification_summary", person, status="sending")
    sent = _mail("notification_summary", person, status="sent")
    plain = _mail("notification_summary", person)
    db.add_all([queued, sending, sent, plain])
    await db.flush()

    def summarized(outbox: EmailOutbox, kind: str, category: str) -> NotificationLog:
        return NotificationLog(event="email_summarized", channel="email",
                               person_id=person.id, outbox_id=outbox.id, kind=kind,
                               category=category)

    db.add_all([summarized(queued, "learning_overdue", "learning"),
                summarized(queued, "wiki_comment", "wiki"),
                summarized(sending, "learning_complete", "learning"),
                summarized(sent, "learning_overdue", "learning"),
                summarized(plain, "wiki_comment", "wiki")])
    await db.commit()
    kept = {sent.id, plain.id}
    go_copy()

    lines, code = await cli._learning_strip()

    assert code == 0 and lines[0] == "Learning data removed:"
    assert "  email_outbox: 2" in lines
    assert set(await db.scalars(select(EmailOutbox.id))) == kept


def test_a_failing_step_leaves_every_row(renderer, cli_db, go_copy, monkeypatch):  # noqa: F811
    _run(cli_db, _everything)
    before = _run(cli_db, _snapshot)
    go_copy()

    class StripBoom(Exception):
        pass

    async def boom(*args, **kwargs):
        raise StripBoom("the audit step failed")

    monkeypatch.setattr(strip_mod, "_delete_audit", boom)     # after every other delete
    result = runner.invoke(cli.app, ["learning-strip"])

    assert result.exit_code == cli.EXIT_FAILED
    assert result.stderr.strip() == ("Couldn't remove the Learning data (StripBoom). "
                                     "Nothing was deleted.")
    assert result.stdout == ""
    assert _run(cli_db, _snapshot) == before


async def test_the_strip_refuses_with_learning_on(db, renderer, apps_env):  # noqa: F811
    await _everything(db)
    before = await _snapshot(db)
    apps_env("")

    assert await cli._learning_strip() == ([LEARNING_ON_LINE], cli.EXIT_STRIP_LEARNING_ON)
    assert await _snapshot(db) == before


def test_the_command_prints_the_refusal_and_exits_with_its_code(apps_env, cli_db):  # noqa: F811
    apps_env("")
    result = runner.invoke(cli.app, ["learning-strip"])
    assert result.exit_code == cli.EXIT_STRIP_LEARNING_ON
    assert result.stdout == LEARNING_ON_LINE + "\n"


async def test_the_strip_refuses_where_learning_ran(db, renderer, go_copy):  # noqa: F811
    await _everything(db)
    await record_ran(db, "https://API.copy.test/")
    await db.commit()
    before = await _snapshot(db)
    go_copy()

    assert await cli._learning_strip() == ([RAN_HERE_LINE], cli.EXIT_STRIP_RAN_HERE)
    assert await _snapshot(db) == before

    # a copy of demo carries demo's record, not this environment's
    await db.execute(delete(SystemConfig).where(SystemConfig.section == RAN_SECTION))
    await record_ran(db, "https://api.demo.test")
    await db.commit()
    lines, code = await cli._learning_strip()
    assert code == 0 and lines[0] == "Learning data removed:"
    assert await db.scalar(_count(WikiSpace, WikiSpace.key == "learning")) == 0


def test_a_cross_space_child_blocks_the_strip(renderer, cli_db, go_copy):  # noqa: F811
    async def stray_child(db):
        await _everything(db)
        folder = await db.scalar(select(WikiNode).join(
            WikiSpace, WikiSpace.id == WikiNode.space_id).where(
            WikiSpace.key == "learning", WikiNode.kind == "folder").limit(1))
        ops = await db.scalar(select(WikiSpace).where(WikiSpace.key == "ops-guides"))
        db.add(WikiNode(space_id=ops.id, parent_id=folder.id, path=[folder.id], kind="page",
                        title="Stray"))
        await db.commit()

    _run(cli_db, stray_child)
    before = _run(cli_db, _snapshot)
    go_copy()
    result = runner.invoke(cli.app, ["learning-strip"])

    assert result.exit_code == cli.EXIT_FAILED
    assert result.stderr.strip() == ("Couldn't remove the Learning data (StripBlocked). "
                                     "Nothing was deleted.")
    assert _run(cli_db, _snapshot) == before


def test_learning_strip_help_exits_0():
    result = runner.invoke(cli.app, ["learning-strip", "--help"])
    assert result.exit_code == 0


# ── the "ran Learning" record ────────────────────────────────────────


def test_normalize_url():
    assert normalize_url("  HTTPS://API.Copy.test/ ") == "https://api.copy.test"
    assert normalize_url("https://api.copy.test//") == "https://api.copy.test"


async def test_record_ran_is_idempotent_and_keeps_a_list(db):
    for url in ("https://API.one.test/", "https://api.two.test",
                "https://api.one.test", "HTTPS://API.TWO.TEST/"):
        await record_ran(db, url)
        await db.commit()
    row = await db.scalar(select(SystemConfig).where(SystemConfig.section == RAN_SECTION)
                          .execution_options(populate_existing=True))
    assert row.data["api_base_urls"] == ["https://api.one.test", "https://api.two.test"]
    assert await ran_here(db, "https://api.one.test/")
    assert await ran_here(db, "https://API.TWO.test")
    assert not await ran_here(db, "https://api.three.test")


async def test_ran_here_with_no_record_is_false(db):
    assert not await ran_here(db, COPY_URL)


async def _ran_record():
    async with get_sessionmaker()() as db:
        row = await db.get(SystemConfig, RAN_SECTION)
        return row.data if row is not None else None


async def test_the_api_start_records_learning_ran(apps_env):
    # TestClient runs the app on its own loop: drop the pytest-loop engine first
    await dispose_engine()
    with TestClient(create_app()):
        pass
    assert await _ran_record() == {
        "api_base_urls": [normalize_url(get_settings().api_base_url)]}

    async with get_sessionmaker()() as db:
        await db.execute(delete(SystemConfig).where(SystemConfig.section == RAN_SECTION))
        await db.commit()
    apps_env(LEARNING_OFF_APPS)
    await dispose_engine()
    with TestClient(create_app()):
        pass
    assert await _ran_record() is None


async def test_the_learning_sweep_records_learning_ran(apps_env, monkeypatch):
    from serversherpa.notifications import worker as worker_mod

    async def sweep(maker):
        return {"invites": 0, "reminders": 0, "overdue": 0, "errors": 0}

    monkeypatch.setattr(worker_mod, "run_learning_once", sweep)
    apps_env(LEARNING_OFF_APPS)
    await worker_mod.run_learning(get_sessionmaker(), {"failed": False})
    assert await _ran_record() is None

    apps_env("")
    await worker_mod.run_learning(get_sessionmaker(), {"failed": False})
    assert await _ran_record() == {
        "api_base_urls": [normalize_url(get_settings().api_base_url)]}


async def test_remember_learning_ran_never_raises(monkeypatch, caplog):
    async def broken(db, api_base_url):
        raise RuntimeError("password=hunter2 in the error text")

    monkeypatch.setattr(strip_mod, "record_ran", broken)
    caplog.set_level(logging.WARNING, logger="serversherpa.learning.strip")
    assert await remember_learning_ran(get_sessionmaker()) is None
    assert "RuntimeError" in caplog.text
    assert "hunter2" not in caplog.text           # the class only, never the text
    assert await _ran_record() is None
