"""One person's audit history: rows they acted in, plus rows about their
person / account / sign-ins (admin resets, failed logins against their
email — those carry actor NULL and entity_id = the typed email).

Shared by /auth/me/activity and /users/{id}/activity so the "about this
person" rule has one home. Returns plain dicts shaped like MyActivityItem;
the routes wrap them. While Learning is off they leave out its hidden role
and resource, as GET /audit does (access/resources.py)."""

import uuid

from sqlalchemy import and_, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.access.resources import shown_audit_changes, shown_audit_rows
from serversherpa.db.models import AuditLog, Person
from serversherpa.services.entity_refs import resolve_entity_refs

ABOUT_ENTITY_TYPES = ("person", "user_account", "auth")

# Note and file changes made BY OTHERS on this person's record carry
# filenames and visibility levels — including for Internal/Admin items the
# person may not read — so the person's own feed (/auth/me/activity) leaves
# them out. Admins reading /users/{id}/activity still see them.
HIDDEN_WHEN_BY_OTHERS_PREFIXES = ("note.", "attachment.")


async def person_activity(
    db: AsyncSession, person_id: uuid.UUID, login_email: str | None, *, limit: int = 50,
    hide_others_note_file_changes: bool = False,
) -> list[dict]:
    about_filters = ([not_(or_(*(AuditLog.action.startswith(p)
                                 for p in HIDDEN_WHEN_BY_OTHERS_PREFIXES)))]
                     if hide_others_note_file_changes else [])
    identities = [str(person_id)]
    if login_email:
        identities.append(login_email)
    rows = (await db.execute(
        select(AuditLog, Person)
        .outerjoin(Person, Person.id == AuditLog.actor_person_id)
        .where(or_(
            AuditLog.actor_person_id == person_id,
            and_(AuditLog.entity_type.in_(ABOUT_ENTITY_TYPES),
                 AuditLog.entity_id.in_(identities),
                 *about_filters),
        ), *shown_audit_rows())
        .order_by(AuditLog.at.desc())
        .limit(limit)
    )).all()
    refs = await resolve_entity_refs(db, {
        (log.entity_type, log.entity_id) for log, _ in rows
        if log.entity_id is not None})
    return [{
        "id": log.id, "at": log.at, "action": log.action,
        "entity_type": log.entity_type, "entity_id": log.entity_id,
        "ip": str(log.ip) if log.ip else None,
        "by_me": log.actor_person_id == person_id,
        "actor_name": (actor.display_name
                       if actor is not None and log.actor_person_id != person_id
                       else None),
        "changes": shown_audit_changes(log.changes or {}),
        "entity_name": refs.get((log.entity_type, log.entity_id or ""), {}).get("name"),
        "entity_summary": refs.get((log.entity_type, log.entity_id or ""), {})
                              .get("summary", {}),
    } for log, actor in rows]
