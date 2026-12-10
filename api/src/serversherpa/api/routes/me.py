"""Self-service endpoints: my profile (view/edit), my active sessions, my
notification groups (the list to join from, and join/leave requests), my
watches (what I hear about because I watch it, or my groups do) and my asset
watches (one asset, for its next update or a status, heard once)."""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Cookie, HTTPException, Query, Response
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.api.deps import CurrentUser, DbSession, raise_if_reused, require_password_length
from serversherpa.api.routes.auth import TRUST_COOKIE, clear_trust_cookie
from serversherpa.api.routes.notifications import _request_out
from serversherpa.api.routes.wiki.watches import audit_unwatch as audit_wiki_unwatch
from serversherpa.api.routes.wiki.watches import audit_watch as audit_wiki_watch
from serversherpa.api.schemas import (
    AssetWatchIn,
    AssetWatchOut,
    AssetWatchPatch,
    AssetWatchStateOut,
    BiometricKeyOut,
    ChangePasswordIn,
    MembershipRequestCreateIn,
    MembershipRequestOut,
    MyActivityItem,
    MyNotificationGroupOut,
    MyPendingRequestOut,
    MyTrustedBrowserOut,
    MyTrustedBrowsersOut,
    PersonDetail,
    ProfileUpdateIn,
    SessionItem,
    WatchIn,
    WatchKindsIn,
    WatchOut,
    WatchStateOut,
)
from serversherpa.config import get_settings
from serversherpa.db.models import (
    AuthSession,
    NotificationGroup,
    NotificationGroupMember,
    NotificationMembershipRequest,
    NotificationWatch,
    TrustedDevice,
)
from serversherpa.db.ordering import natural
from serversherpa.notifications.asset_watches import (
    AssetWatchError,
    add_asset_watch,
    asset_watch_out,
    asset_watch_state,
    change_asset_watch,
    list_asset_watches,
    remove_asset_watch,
)
from serversherpa.notifications.requests import RequestError, cancel_request, create_request
from serversherpa.notifications.watches import (
    EVERYTHING,
    WIKI_THINGS,
    WatchError,
    add_watch,
    can_open,
    clean_kinds,
    own_watch_on,
    person_watches,
    thing_of,
    watch_target,
    watch_view,
)
from serversherpa.security.passwords import verify_password
from serversherpa.services import biometric
from serversherpa.services import totp as totp_service
from serversherpa.services.activity import ABOUT_ENTITY_TYPES, person_activity
from serversherpa.services.audit import audit, diff, snapshot
from serversherpa.services.auth import revoke_family
from serversherpa.services.password_policy import apply_password
from serversherpa.services.sessions import live_session_rows
from serversherpa.services.storage import presign_get
from serversherpa.status.availability import is_developer

router = APIRouter(prefix="/auth/me", tags=["me"])


def _detail(person, account=None) -> PersonDetail:
    out = PersonDetail.model_validate(person)
    out.avatar_url = presign_get(person.avatar_key)
    if account is not None:
        out.password_updated_at = account.password_updated_at
    return out


@router.get("/profile", response_model=PersonDetail)
async def get_profile(user: CurrentUser) -> PersonDetail:
    return _detail(user.person, user.account)


ABOUT_ME_ENTITY_TYPES = ABOUT_ENTITY_TYPES


@router.get("/activity", response_model=list[MyActivityItem])
async def my_activity(user: CurrentUser, db: DbSession) -> list[MyActivityItem]:
    """The signed-in user's history: rows they acted in, plus rows about
    their person/account/auth identity (admin resets, failed logins against
    their email — those carry actor NULL and entity_id = the typed email)."""
    rows = await person_activity(db, user.person.id, user.account.email, limit=50,
                                hide_others_note_file_changes=True)
    return [MyActivityItem(**row) for row in rows]


@router.patch("/profile", response_model=PersonDetail)
async def update_profile(
    body: ProfileUpdateIn, user: CurrentUser, db: DbSession
) -> PersonDetail:
    data = body.model_dump(exclude_unset=True)
    for required in ("first_name", "last_name", "country"):
        if required in data and data[required] is None:
            raise HTTPException(status_code=422, detail={"code": f"{required}_required"})

    fields = list(data.keys())
    before = snapshot(user.person, fields)
    for field, value in data.items():
        setattr(user.person, field, value)
    user.person.updated_at = datetime.now(UTC)

    changes = diff(before, snapshot(user.person, fields))
    if changes:
        audit(db, actor_id=user.person.id, entity_type="person",
              entity_id=str(user.person.id), action="update",
              changes=changes)

    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        # partial unique index on people.email
        raise HTTPException(status_code=409, detail={"code": "email_in_use"}) from None

    return _detail(user.person, user.account)


@router.get("/sessions", response_model=list[SessionItem])
async def list_sessions(user: CurrentUser, db: DbSession) -> list[SessionItem]:
    rows = await live_session_rows(db, user.person.id)
    items = [SessionItem(**row, current=row["family_id"] == user.session.family_id)
             for row in rows]
    items.sort(key=lambda i: not i.current)   # stable: current first, then most recent
    return items


@router.delete("/sessions/{family_id}", status_code=204)
async def revoke_session(
    family_id: uuid.UUID, user: CurrentUser, db: DbSession
) -> None:
    owned = await db.scalar(
        select(AuthSession.id).where(
            AuthSession.family_id == family_id,
            AuthSession.person_id == user.person.id,
        ).limit(1)
    )
    if owned is None:
        raise HTTPException(status_code=404, detail={"code": "session_not_found"})
    await revoke_family(db, family_id, reason="logout")
    audit(db, actor_id=user.person.id, entity_type="auth",
          entity_id=str(user.person.id), action="session.revoke",
          changes={"family_id": {"from": str(family_id), "to": None}})
    await db.commit()


@router.get("/trusted-browsers", response_model=MyTrustedBrowsersOut)
async def list_trusted_browsers(
    user: CurrentUser, db: DbSession,
    ss_trust: Annotated[str | None, Cookie(alias=TRUST_COOKIE)] = None,
) -> MyTrustedBrowsersOut:
    """Browsers that skip my two-factor code, newest first. `current` marks
    the one making this request (its ss_trust cookie matches the row)."""
    here = totp_service.trust_token_hash(ss_trust)
    rows = await totp_service.list_trust(db, user.person.id)
    return MyTrustedBrowsersOut(
        trust_days=get_settings().totp_trust_days,
        browsers=[MyTrustedBrowserOut(
            id=r.id, user_agent=r.user_agent, created_at=r.created_at,
            last_used_at=r.last_used_at, expires_at=r.expires_at,
            current=here is not None and r.token_hash == here) for r in rows])


@router.delete("/trusted-browsers/{trusted_id}", status_code=204)
async def forget_trusted_browser(
    trusted_id: uuid.UUID, user: CurrentUser, db: DbSession, response: Response,
    ss_trust: Annotated[str | None, Cookie(alias=TRUST_COOKIE)] = None,
) -> None:
    """Forget one of my remembered browsers; forgetting this one also clears
    its cookie."""
    row = await db.get(TrustedDevice, trusted_id)
    current = (row is not None and row.person_id == user.person.id
               and row.token_hash == totp_service.trust_token_hash(ss_trust))
    if not await totp_service.forget_trust(db, user.person.id, trusted_id):
        raise HTTPException(status_code=404, detail={"code": "trusted_browser_not_found"})
    audit(db, actor_id=user.person.id, entity_type="user_account",
          entity_id=str(user.person.id), action="totp.trust_forget",
          changes={"trusted_browser_id": str(trusted_id)})
    await db.commit()
    if current:
        clear_trust_cookie(response)


@router.delete("/trusted-browsers", status_code=204)
async def forget_all_trusted_browsers(
    user: CurrentUser, db: DbSession, response: Response,
) -> None:
    """Forget every remembered browser of mine and clear this one's cookie."""
    count = len(await totp_service.list_trust(db, user.person.id))
    await totp_service.revoke_trust(db, user.person.id)
    if count:
        audit(db, actor_id=user.person.id, entity_type="user_account",
              entity_id=str(user.person.id), action="totp.trust_forget_all",
              changes={"count": count})
    await db.commit()
    clear_trust_cookie(response)


@router.get("/biometric-keys", response_model=list[BiometricKeyOut])
async def list_my_biometric_keys(user: CurrentUser, db: DbSession) -> list[BiometricKeyOut]:
    """My live biometric sign-in keys (one per phone), newest first."""
    return [BiometricKeyOut(**row)
            for row in await biometric.list_live_keys(db, user.person.id)]


@router.delete("/biometric-keys/{key_id}", status_code=204)
async def forget_my_biometric_key(key_id: uuid.UUID, user: CurrentUser, db: DbSession) -> None:
    """Forget one of my biometric keys (reason `forgotten`). Never frozen,
    like forgetting a remembered browser: it only closes a way in."""
    key = await biometric.live_key_by_id(db, user.person.id, key_id)
    if key is None:
        raise HTTPException(status_code=404, detail={"code": "biometric_key_not_found"})
    device_id = key.device_id
    await biometric.revoke_keys(db, person_id=user.person.id, key_id=key_id,
                                reason="forgotten", actor_id=user.person.id)
    audit(db, actor_id=user.person.id, entity_type="user_account",
          entity_id=str(user.person.id), action="biometric_forget",
          changes={"key_id": str(key_id), "device_id": str(device_id)})
    await db.commit()


@router.post("/password", status_code=204)
async def change_password(
    body: ChangePasswordIn, user: CurrentUser, db: DbSession
) -> None:
    """Self-service password change. Requires the current password; on
    success every OTHER login (family) is revoked — a stolen session
    can't ride through a password rotation."""
    require_password_length(body.new_password)
    pepper = get_settings().password_pepper.get_secret_value()
    account = user.account

    if account.password_hash is None or not verify_password(
            account.password_hash, body.current_password, pepper=pepper):
        raise HTTPException(status_code=403,
                            detail={"code": "invalid_current_password"})
    if verify_password(account.password_hash, body.new_password, pepper=pepper):
        raise HTTPException(status_code=422, detail={"code": "same_as_current"})

    await raise_if_reused(db, account, body.new_password)

    now = datetime.now(UTC)
    await apply_password(db, account, body.new_password, must_change=False, now=now)

    await db.execute(
        update(AuthSession)
        .where(AuthSession.person_id == account.person_id,
               AuthSession.family_id != user.session.family_id,
               AuthSession.revoked_at.is_(None))
        .values(revoked_at=now, revoke_reason="password_change")
    )
    audit(db, actor_id=user.person.id, entity_type="user_account",
          entity_id=str(user.person.id), action="password.change")
    await db.commit()


# ── notification groups: self-service (any signed-in person) ─────────
# Approval lives under /notifications/requests (routes/notifications.py,
# gated notifications:change); this reuses that module's `_request_out` so
# both routers share one payload shape. A group carries no delivery settings
# (a person's own switches and schedule decide email), so there is nothing
# here to customize: a person finds a group, asks to join or leave, and waits
# for an approver.

def _my_group_out(group: NotificationGroup, member_count: int, is_member: bool,
                  pending: NotificationMembershipRequest | None,
                  ) -> MyNotificationGroupOut:
    return MyNotificationGroupOut(
        id=group.id, name=group.name, description=group.description,
        member_count=member_count, is_member=is_member,
        pending_request=(MyPendingRequestOut(
            id=pending.id, action=pending.action, note=pending.note,
            created_at=pending.created_at) if pending is not None else None))


@router.get("/notification-groups", response_model=list[MyNotificationGroupOut])
async def list_my_groups(
    user: CurrentUser, db: DbSession, q: str = "",
) -> list[MyNotificationGroupOut]:
    conditions = [NotificationGroup.enabled.is_(True)]
    if q:
        needle = f"%{q}%"
        conditions.append(or_(NotificationGroup.name.ilike(needle),
                              NotificationGroup.description.ilike(needle)))
    rows = (await db.execute(
        select(NotificationGroup, func.count(NotificationGroupMember.person_id))
        .outerjoin(NotificationGroupMember,
                   NotificationGroupMember.group_id == NotificationGroup.id)
        .where(*conditions)
        .group_by(NotificationGroup.id)
        .order_by(natural(NotificationGroup.name)))).all()

    # one query for the caller's memberships, one for their pending
    # requests — no per-group lookup.
    memberships = set(await db.scalars(
        select(NotificationGroupMember.group_id).where(
            NotificationGroupMember.person_id == user.person.id)))
    pending = {r.group_id: r for r in (await db.scalars(
        select(NotificationMembershipRequest).where(
            NotificationMembershipRequest.person_id == user.person.id,
            NotificationMembershipRequest.status == "pending")))}

    return [_my_group_out(group, count, group.id in memberships,
                          pending.get(group.id))
            for group, count in rows]


@router.post("/notification-groups/{group_id}/requests",
             response_model=MembershipRequestOut, status_code=201)
async def create_my_request(
    group_id: uuid.UUID, body: MembershipRequestCreateIn,
    user: CurrentUser, db: DbSession,
) -> MembershipRequestOut:
    group = await db.get(NotificationGroup, group_id)
    if group is None:
        raise HTTPException(status_code=404, detail={"code": "group_not_found"})
    try:
        req = await create_request(db, person=user.person, group=group,
                                   action=body.action, note=body.note)
        await db.commit()
    except RequestError as e:
        raise HTTPException(status_code=e.status, detail={"code": e.code}) from None
    except IntegrityError:
        # the partial unique index (one pending request per group+person)
        # loses a create/create race — same outward result as the ordinary
        # pending-duplicate rule check inside create_request.
        await db.rollback()
        raise HTTPException(status_code=409, detail={"code": "request_pending"}) from None
    return _request_out(req, group.name, user.person.display_name)


@router.delete("/notification-groups/requests/{request_id}", status_code=204)
async def cancel_my_request(
    request_id: uuid.UUID, user: CurrentUser, db: DbSession,
) -> None:
    try:
        await cancel_request(db, request_id=request_id, person_id=user.person.id)
    except RequestError as e:
        raise HTTPException(status_code=e.status, detail={"code": e.code}) from None
    await db.commit()


# ── watches: what I hear about because I watch it, or my groups do ───
# Anyone signed in can watch what they can open. The rules live in
# notifications/watches.py; a WatchError becomes the same {"code"} answer
# as elsewhere here. My own watches are audited on my account (`user_account`:
# watch.add, watch.update, watch.remove) when I start, change and stop them, as
# a group's are on the group. A watch on the wiki is the wiki's own as well, so
# it writes the wiki's audit instead (`wiki_watch`), never a second row here.

def _watch_http(err: WatchError | AssetWatchError) -> HTTPException:
    return HTTPException(status_code=err.status, detail={"code": err.code})


async def _my_watch(db: AsyncSession, watch_id: uuid.UUID,
                    person_id: uuid.UUID) -> NotificationWatch:
    """One of my own watches. Anyone else's (or none) is a 404."""
    watch = await db.get(NotificationWatch, watch_id)
    if watch is None or watch.person_id != person_id:
        raise HTTPException(status_code=404, detail={"code": "watch_not_found"})
    return watch


@router.get("/watches", response_model=list[WatchOut])
async def list_my_watches(user: CurrentUser, db: DbSession) -> list[WatchOut]:
    """My own watches, then those of the Active groups I belong to, each newest first.
    Only things I can open now are listed; the rest stay stored and silent."""
    return [WatchOut.from_view(view) for view in await person_watches(db, user.person.id)]


@router.get("/watches/state", response_model=WatchStateOut)
async def my_watch_state(
    thing: str, thing_id: Annotated[uuid.UUID, Query(alias="id")],
    user: CurrentUser, db: DbSession,
) -> WatchStateOut:
    """Whether I watch this thing myself, for the Watch button. A group's watch of it
    doesn't count."""
    try:
        watch = await own_watch_on(db, user.person.id, thing, thing_id)
    except WatchError as err:
        raise _watch_http(err) from None
    if watch is None:
        return WatchStateOut(watching=False, watch_id=None, kinds=[])
    return WatchStateOut(watching=True, watch_id=watch.id, kinds=list(watch.kinds))


def _on_the_wiki(watch: NotificationWatch) -> bool:
    """A watch on a wiki library, folder or page: the wiki's own as well, which the wiki
    audits (api/routes/wiki/watches.py)."""
    thing = thing_of(watch)
    return thing is not None and thing.type in WIKI_THINGS


@router.post("/watches", response_model=WatchOut, status_code=201)
async def create_my_watch(body: WatchIn, user: CurrentUser, db: DbSession) -> WatchOut:
    """Watch a thing I can open, or chosen events everywhere. One watch each: watching again
    is a 409, and the events are changed on the watch that is there. Starting one is audited on
    my account, except a wiki watch, which is recorded as the wiki records its own."""
    try:
        watch = await add_watch(
            db, thing=body.thing, thing_id=body.id, kinds=body.kinds,
            viewer_id=user.person.id, viewer_access=user.access,
            created_by=user.person.id, person_id=user.person.id)
        view = await watch_view(db, watch)
    except WatchError as err:
        raise _watch_http(err) from None
    if _on_the_wiki(watch):
        audit_wiki_watch(db, actor_id=user.person.id, watch=watch)
    else:
        audit(db, actor_id=user.person.id, entity_type="user_account",
              entity_id=str(user.person.id), action="watch.add",
              changes={**watch_target(watch), "kinds": list(watch.kinds)})
    await db.commit()
    return WatchOut.from_view(view)


@router.patch("/watches/{watch_id}", response_model=WatchOut)
async def update_my_watch(
    watch_id: uuid.UUID, body: WatchKindsIn, user: CurrentUser, db: DbSession,
) -> WatchOut:
    """Choose the events of one of my watches; none means every event that applies. A wiki
    watch names none (it hears every page update and comment): any is 422 `invalid_kind`.
    Choosing the events it already has changes nothing and is not audited."""
    watch = await _my_watch(db, watch_id, user.person.id)
    # A watch on something I can't open stays stored but out of sight, as in the list: its
    # answer would carry the thing's name.
    if not await can_open(db, user.person.id, watch):
        raise HTTPException(status_code=404, detail={"code": "watch_not_found"})
    thing = thing_of(watch)
    before = list(watch.kinds)
    try:
        watch.kinds = clean_kinds(thing.type if thing is not None else EVERYTHING, body.kinds)
        view = await watch_view(db, watch)
    except WatchError as err:
        raise _watch_http(err) from None
    if watch.kinds != before and not _on_the_wiki(watch):
        audit(db, actor_id=user.person.id, entity_type="user_account",
              entity_id=str(user.person.id), action="watch.update",
              changes={**watch_target(watch),
                       "kinds": {"from": before, "to": list(watch.kinds)}})
    await db.commit()
    return WatchOut.from_view(view)


@router.delete("/watches/{watch_id}", status_code=204)
async def delete_my_watch(watch_id: uuid.UUID, user: CurrentUser, db: DbSession) -> None:
    """Stop watching. Any watch of mine can go, whether or not I can still open its thing. A
    wiki watch's end is recorded as the wiki records its own (`wiki_watch` `unwatch`), so the
    wiki's history stays whole whichever page stopped it; any other is audited on my account
    (`watch.remove`)."""
    watch = await _my_watch(db, watch_id, user.person.id)
    if _on_the_wiki(watch):
        audit_wiki_unwatch(db, actor_id=user.person.id, watch=watch)
    else:
        audit(db, actor_id=user.person.id, entity_type="user_account",
              entity_id=str(user.person.id), action="watch.remove", changes=watch_target(watch))
    await db.delete(watch)
    await db.commit()


# ── asset watches: one asset, for its next update or a status, heard once ───
# I watch an asset on its own or on an initiative it is on, if I can open the asset, and the
# initiative too for a watch there. The rules live in notifications/asset_watches.py, which
# audits each write on my account as my other watches are (watch.add, watch.update,
# watch.remove, with thing "asset"); an AssetWatchError becomes the same {"code"} answer as a
# WatchError.

@router.get("/asset-watches", response_model=list[AssetWatchOut])
async def list_my_asset_watches(user: CurrentUser, db: DbSession) -> list[AssetWatchOut]:
    """My asset watches, newest first. Only those whose asset (and initiative, for one set
    there) I can open now are listed; the rest stay stored."""
    return await list_asset_watches(db, user.person.id)


@router.get("/asset-watches/state", response_model=AssetWatchStateOut)
async def my_asset_watch_state(
    asset_id: uuid.UUID, user: CurrentUser, db: DbSession,
    initiative_id: uuid.UUID | None = None,
) -> AssetWatchStateOut:
    """Whether I watch this asset in this place, on its own or on `initiative_id`, for the
    Watch button."""
    return await asset_watch_state(db, user.person.id, asset_id, initiative_id)


@router.post("/asset-watches", response_model=AssetWatchOut, status_code=201)
async def create_my_asset_watch(
    body: AssetWatchIn, user: CurrentUser, db: DbSession,
) -> AssetWatchOut:
    """Watch an asset for its next update or for a status, on its own or on an initiative it is
    on. One watch per asset and place: watching again is a 409, and what it waits for is
    changed on the watch that is there."""
    try:
        watch = await add_asset_watch(
            db, user.person.id, asset_id=body.asset_id, initiative_id=body.initiative_id,
            condition=body.condition, status=body.status,
            developer=is_developer(user))
        out = await asset_watch_out(db, watch)
    except AssetWatchError as err:
        raise _watch_http(err) from None
    await db.commit()
    return out


@router.patch("/asset-watches/{watch_id}", response_model=AssetWatchOut)
async def update_my_asset_watch(
    watch_id: uuid.UUID, body: AssetWatchPatch, user: CurrentUser, db: DbSession,
) -> AssetWatchOut:
    """Change what one of my asset watches waits for. It starts over: a new snapshot of the
    asset, and a new time."""
    try:
        watch = await change_asset_watch(db, user.person.id, watch_id,
                                         condition=body.condition, status=body.status,
                                         developer=is_developer(user))
        out = await asset_watch_out(db, watch)
    except AssetWatchError as err:
        raise _watch_http(err) from None
    await db.commit()
    return out


@router.delete("/asset-watches/{watch_id}", status_code=204)
async def delete_my_asset_watch(watch_id: uuid.UUID, user: CurrentUser, db: DbSession) -> None:
    """Stop watching an asset, whether or not I can still open it."""
    try:
        await remove_asset_watch(db, user.person.id, watch_id)
    except AssetWatchError as err:
        raise _watch_http(err) from None
    await db.commit()
