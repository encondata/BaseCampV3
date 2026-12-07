"""Users directory — people who can log in. Staff/admin only."""

from datetime import UTC, datetime

import uuid

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError

from serversherpa.access.apply import ORG_ANCHORS, apply_global_roles, apply_groups
from serversherpa.access.role_mix import assert_no_client_worker_mix
from serversherpa.access.defaults import GATE_BYPASS_RANK
from serversherpa.access.effective import effective_cells
from serversherpa.access.resolver import can_touch_rank
from serversherpa.access.resources import (
    REGISTRY, hidden_resources, hidden_roles, shown_resources, shown_role_names,
)
from serversherpa.access.scope import scope_conditions
from serversherpa.api.deps import (
    AuthContext, DbSession, client_ip, raise_if_reused, require_password_length,
    require_permission,
)
from serversherpa.api.schemas import (
    AccessGroupsOut,
    AccessGroupsUpdateIn,
    AccountCreateIn,
    BiometricKeyOut,
    MyActivityItem,
    OrgRefOut,
    PartnerRef,
    PersonDetail,
    PersonRef,
    ProfileUpdateIn,
    ResetPasswordIn,
    RolesUpdateIn,
    TotpRequiredIn,
    TrustedBrowserOut,
    TrustedBrowsersOut,
    UserAccessBlock,
    UserAccessGroupRow,
    UserCreateIn,
    UserDetailAccount,
    UserDetailOut,
    UserDetailPerson,
    UserItem,
    UserNotificationGroup,
    UserOverrideRow,
    UserRoleGrant,
    UserSessionRow,
    UserWorkerCard,
)
from serversherpa.config import get_settings
from serversherpa.db.models import (
    AccessGroup, AccessGroupMember, AuthSession, Client, ClientContactGroup,
    NotificationGroup,
    NotificationGroupMember, NotificationMembershipRequest, Partner,
    PermissionOverride, Person, PersonRole,
    ResourceGroupGate, Role, UserAccount, WorkerLevel, WorkerProfile,
)
from serversherpa.db.ordering import natural
from serversherpa.mail import email_enabled
from serversherpa.notifications import reset_requests
from serversherpa.notifications.requests import resolve_copies
from serversherpa.services import biometric, invites, push_registrations
from serversherpa.services import totp as totp_service
from serversherpa.services.activity import person_activity
from serversherpa.services.audit import audit, diff, snapshot
from serversherpa.services.move_password import KIOSK_MOVE_SOURCE
from serversherpa.services.password_policy import apply_password
from serversherpa.services.sessions import live_session_rows, revoke_all_sessions
from serversherpa.services.storage import presign_get
from serversherpa.status.labels import level_colors, level_fields, status_fields, status_labels
from sqlalchemy.exc import IntegrityError as _IntegrityError  # noqa: F401 (re-exported name kept)

router = APIRouter(prefix="/users", tags=["users"])


def _status(account: UserAccount, now: datetime) -> str:
    if account.disabled_at is not None:
        return "disabled"
    if account.password_hash is None:
        # never had a password: an invite (or a link) not used yet
        return "invited"
    if account.locked_until is not None and account.locked_until > now:
        return "locked"
    return "active"


@router.get("", response_model=list[UserItem])
async def list_users(
    db: DbSession,
    actor: AuthContext = require_permission("users", "view"),
) -> list[UserItem]:
    now = datetime.now(UTC)

    query = (
        select(Person, UserAccount)
        .join(UserAccount, UserAccount.person_id == Person.id)
        # a move's hidden kiosk identity is not a user anyone manages
        .where(Person.source != KIOSK_MOVE_SOURCE)
        .order_by(natural(Person.last_name), natural(Person.first_name))
    )
    cond = scope_conditions("users", actor.access, actor.person.id)
    if cond is not None:
        query = query.where(cond)
    rows = (await db.execute(query)).all()

    person_ids = [p.id for p, _ in rows]
    role_rows = (await db.execute(
        select(PersonRole.person_id, PersonRole.role, Role.rank)
        .join(Role, Role.name == PersonRole.role)
        .where(PersonRole.person_id.in_(person_ids or [None]),
               PersonRole.revoked_at.is_(None))
        .order_by(natural(PersonRole.role))
    )).all()
    roles_by_person: dict = {}
    rank_by_person: dict = {}
    hidden = hidden_roles()
    for pid, role, rank in role_rows:
        # a hidden role (learning_admin while Learning is off) isn't listed,
        # but still counts toward the rank the rank checks use
        if role not in hidden:
            roles_by_person.setdefault(pid, []).append(role)
        rank_by_person[pid] = max(rank_by_person.get(pid, 0), rank)

    return [  # noqa: C416 — explicit construction keeps the mapping obvious
        UserItem(
            person_id=person.id,
            first_name=person.first_name,
            last_name=person.last_name,
            preferred_name=person.preferred_name,
            display_name=person.display_name,
            job_title=person.job_title,
            phone=person.phone,
            contact_email=person.email,
            login_email=account.email,
            roles=roles_by_person.get(person.id, []),
            status=_status(account, now),
            must_change_password=account.must_change_password,
            last_login_at=account.last_login_at,
            account_created_at=account.created_at,
            archived_at=person.archived_at,
            max_rank=rank_by_person.get(person.id, 0),
            avatar_url=presign_get(person.avatar_key),
        )
        for person, account in rows
    ]


async def _person_refs(db: DbSession, ids: set) -> dict:
    """id -> PersonRef for a batch of granter/adder/setter ids (None dropped)."""
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    people = await db.scalars(select(Person).where(Person.id.in_(wanted)))
    return {p.id: PersonRef(id=p.id, display_name=p.display_name) for p in people}


async def _org_refs(db: DbSession, client_ids: set, partner_ids: set) -> dict:
    """(kind, id) -> OrgRefOut."""
    out: dict = {}
    if client_ids:
        for cid, name in (await db.execute(
                select(Client.id, Client.name).where(Client.id.in_(client_ids)))).all():
            out[("client", cid)] = OrgRefOut(kind="client", id=cid, name=name)
    if partner_ids:
        for pid, name in (await db.execute(
                select(Partner.id, Partner.name).where(Partner.id.in_(partner_ids)))).all():
            out[("partner", pid)] = OrgRefOut(kind="partner", id=pid, name=name)
    return out


async def _visible_user(
    db: DbSession, actor: AuthContext, person_id: uuid.UUID,
) -> tuple[Person, UserAccount]:
    """The person + account if the actor may see that user row (users:view
    scope, the same rule as the list and the detail); 404 otherwise."""
    query = (select(Person, UserAccount)
             .join(UserAccount, UserAccount.person_id == Person.id)
             .where(Person.id == person_id))
    cond = scope_conditions("users", actor.access, actor.person.id)
    if cond is not None:
        query = query.where(cond)
    row = (await db.execute(query)).first()
    if row is None:
        raise _err(404, "user_not_found")
    return row[0], row[1]


@router.get("/{person_id}", response_model=UserDetailOut)
async def get_user_detail(
    person_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("users", "view"),
) -> UserDetailOut:
    """Everything the user detail page shows, in one payload. Row visibility
    matches the list (users:view + scope). The access block keeps the
    Explorer's rank-60 rule; sessions need users:change, a global actor, and
    the actor must be able to touch the target's rank (or be viewing
    themself) — a rank-40 staffer should not be able to read a founder's
    session IPs and user agents."""
    person, account = await _visible_user(db, actor, person_id)
    now = datetime.now(UTC)

    # ── roles: active grants with rank, org, granter ──
    grant_rows = (await db.execute(
        select(PersonRole, Role)
        .join(Role, Role.name == PersonRole.role)
        .where(PersonRole.person_id == person_id, PersonRole.revoked_at.is_(None))
        .order_by(Role.rank.desc(), natural(Role.name)))).all()
    orgs = await _org_refs(
        db, {g.client_id for g, _ in grant_rows if g.client_id},
        {g.partner_id for g, _ in grant_rows if g.partner_id})

    chips: dict = {}
    if actor.access.is_global:
        chip_rows = (await db.execute(
            select(ClientContactGroup.client_id, ClientContactGroup.group_id)
            .where(ClientContactGroup.person_id == person_id)
            .order_by(ClientContactGroup.group_id))).all()
        for cid, gid in chip_rows:
            chips.setdefault(cid, []).append(gid)

    # ── worker card ──
    worker: UserWorkerCard | None = None
    profile = await db.get(WorkerProfile, person_id)
    if profile is not None:
        partner = await db.get(Partner, profile.partner_id) if profile.partner_id else None
        level_row = await db.get(WorkerLevel, profile.level) if profile.level else None
        worker = UserWorkerCard(
            trade=profile.trade,
            level_title=level_row.title if level_row else None,
            partner=PartnerRef(id=partner.id, name=partner.name) if partner else None,
            **level_fields(profile.level, await level_colors(db)),
            **status_fields(profile.status, await status_labels(db, "worker")),
        )

    # ── notification groups (enabled only) ──
    ng_rows = (await db.execute(
        select(NotificationGroup.id, NotificationGroup.name, NotificationGroupMember.added_at)
        .join(NotificationGroupMember,
              NotificationGroupMember.group_id == NotificationGroup.id)
        .where(NotificationGroupMember.person_id == person_id,
               NotificationGroup.enabled.is_(True))
        .order_by(natural(NotificationGroup.name)))).all()
    notification_groups = [
        UserNotificationGroup(id=group_id, name=name, added_at=added_at)
        for group_id, name, added_at in ng_rows]

    # ── access block (rank-60 rule, same as /access/effective) ──
    access_block: UserAccessBlock | None = None
    can_see_access = actor.access.can("access", "view") and (
        actor.access.max_rank >= GATE_BYPASS_RANK or person_id == actor.person.id)
    override_rows: list[PermissionOverride] = []
    group_member_rows: list = []
    if can_see_access:
        eff = await effective_cells(db, person_id)
        group_member_rows = (await db.execute(
            select(AccessGroup, AccessGroupMember)
            .join(AccessGroupMember, AccessGroupMember.group_id == AccessGroup.id)
            .where(AccessGroupMember.person_id == person_id)
            .order_by(natural(AccessGroup.name)))).all()
        gates_by_group: dict = {}
        if group_member_rows:
            gids = [g.id for g, _ in group_member_rows]
            for res, gid in (await db.execute(
                    select(ResourceGroupGate.resource, ResourceGroupGate.group_id)
                    .where(ResourceGroupGate.group_id.in_(gids),
                           ResourceGroupGate.resource.not_in(hidden_resources())))).all():
                gates_by_group.setdefault(gid, []).append(res)
        override_rows = list(await db.scalars(
            select(PermissionOverride)
            .where(PermissionOverride.person_id == person_id,
                   PermissionOverride.resource.not_in(hidden_resources()))
            .order_by(natural(PermissionOverride.resource), natural(PermissionOverride.action))))
        scope_orgs_map = await _org_refs(db, set(eff.access.client_ids),
                                         set(eff.access.partner_ids))

    # one batched name lookup for every "who did it" column
    refs = await _person_refs(
        db,
        {g.granted_by for g, _ in grant_rows}
        | {m.added_by for _, m in group_member_rows}
        | {o.set_by for o in override_rows})

    if can_see_access:
        shown = shown_resources()
        access_block = UserAccessBlock(
            groups=[UserAccessGroupRow(
                id=g.id, name=g.name, description=g.description,
                gate_count=len(gates_by_group.get(g.id, [])),
                gated_pages=sorted(shown[r].label for r in gates_by_group.get(g.id, [])
                                   if r in shown),
                added_by=refs.get(m.added_by), added_at=m.added_at)
                for g, m in group_member_rows],
            overrides=[UserOverrideRow(
                resource=o.resource,
                resource_label=REGISTRY[o.resource].label if o.resource in REGISTRY
                               else o.resource,
                action=o.action, allow=o.allow, set_by=refs.get(o.set_by), set_at=o.set_at)
                for o in override_rows],
            scope=eff.scope,
            scope_orgs=[scope_orgs_map[k] for k in sorted(scope_orgs_map, key=str)],
            cells=eff.cells,
        )

    # ── sessions (admin view; rank-gated so a rank-40 staffer can't read a
    # founder's session IPs/user agents) ──
    target_max_rank = max((role.rank for _, role in grant_rows), default=0)
    sessions: list[UserSessionRow] | None = None
    if _may_see_device_details(actor, person_id, target_max_rank):
        sessions = [UserSessionRow(**r) for r in await live_session_rows(db, person_id)]

    person_out = UserDetailPerson.model_validate(person)
    person_out.avatar_url = presign_get(person.avatar_key)
    policy = await totp_service.policy_for(db, account)
    return UserDetailOut(
        person=person_out,
        account=UserDetailAccount(
            login_email=account.email, status=_status(account, now),
            must_change_password=account.must_change_password,
            last_login_at=account.last_login_at, created_at=account.created_at,
            password_updated_at=account.password_updated_at,
            totp_enrolled=account.totp_confirmed_at is not None,
            totp_enrolled_at=account.totp_confirmed_at,
            totp_required=account.totp_required,
            totp_effective_required=policy.required,
            two_factor_enabled=policy.enabled),
        roles=[UserRoleGrant(
            role=role.name, label=role.label or role.name, rank=role.rank,
            scope_anchor=role.scope_anchor,
            org=(orgs.get(("client", g.client_id)) if g.client_id
                 else orgs.get(("partner", g.partner_id)) if g.partner_id else None),
            granted_by=refs.get(g.granted_by), granted_at=g.granted_at,
            group_ids=chips.get(g.client_id, []) if g.client_id else [])
            for g, role in grant_rows if role.name not in hidden_roles()],
        max_rank=target_max_rank,
        worker=worker,
        notification_groups=notification_groups,
        access=access_block,
        sessions=sessions,
    )


@router.get("/{person_id}/activity", response_model=list[MyActivityItem])
async def user_activity(
    person_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("audit", "view"),
) -> list[MyActivityItem]:
    """The History tab: rows this person acted in plus rows about their
    person/account/sign-ins — the same query /auth/me/activity runs, pointed
    at the target. `by_me` means the *target* acted."""
    await _require_global(actor)
    account = await db.get(UserAccount, person_id)
    if account is None:
        raise _err(404, "user_not_found")
    rows = await person_activity(db, person_id, account.email, limit=100)
    return [MyActivityItem(**row) for row in rows]


@router.post("", response_model=UserItem, status_code=201)
async def create_user(
    body: UserCreateIn,
    db: DbSession,
    actor: AuthContext = require_permission("users", "add"),
) -> UserItem:
    await _require_global(actor)
    invite = body.create_account and body.invite
    if body.create_account and (not body.login_email
                                or (not invite and not body.temp_password)):
        raise HTTPException(status_code=422, detail={"code": "login_details_required"})
    if invite and not email_enabled():
        raise _err(422, "mail_not_configured")
    if body.create_account and not invite:
        require_password_length(body.temp_password)

    desired = set(body.roles)
    current: set[str] = set()
    role_rows = {r.name: r for r in await db.scalars(
        select(Role).where(Role.name.in_(desired or {""})))}
    for name in desired:
        role = role_rows.get(name)
        if role is None or name in hidden_roles():
            raise _err(422, "unknown_role")
        if role.scope_anchor in ("client", "partner"):
            # org-anchored roles need a client/partner selection, which
            # arrives through the org-contact flows, not this endpoint
            raise _err(422, "role_requires_org")
        if name not in current and not can_touch_rank(
                actor.access.max_rank, role.rank):
            raise _err(403, "rank_too_low")

    now = datetime.now(UTC)
    person = Person(
        first_name=body.first_name,
        last_name=body.last_name,
        preferred_name=body.preferred_name,
        email=body.contact_email,
        phone=body.phone,
        job_title=body.job_title,
        source="manual",
        created_by=actor.person.id,
    )
    db.add(person)
    await db.flush()

    account: UserAccount | None = None
    if body.create_account:
        account = UserAccount(
            person_id=person.id,
            email=body.login_email,
            created_by=actor.person.id,
        )
        db.add(account)
        if invite:
            # no password until the link is used; completing it applies
            # the password with must_change=False
            account.must_change_password = False
        try:
            # the account row must exist before password_history FKs to it
            await db.flush()
        except IntegrityError:
            await db.rollback()
            raise HTTPException(status_code=409, detail={"code": "email_in_use"}) from None
        if invite:
            await invites.send_invite(db, person, account, now=now)
        else:
            await apply_password(db, account, body.temp_password,
                                 must_change=body.must_change_password, now=now)

    for role in dict.fromkeys(body.roles):  # dedupe, keep order
        db.add(PersonRole(person_id=person.id, role=role, granted_by=actor.person.id))

    changes = {"first_name": {"from": None, "to": person.first_name},
               "last_name": {"from": None, "to": person.last_name},
               "roles": {"from": None, "to": list(dict.fromkeys(body.roles))},
               "account": {"from": None, "to": bool(body.create_account)}}
    if invite:
        changes["invited"] = {"from": None, "to": True}
    audit(db, actor_id=actor.person.id, entity_type="person",
          entity_id=str(person.id), action="create", changes=changes)

    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail={"code": "email_in_use"}) from None

    return UserItem(
        person_id=person.id,
        first_name=person.first_name,
        last_name=person.last_name,
        preferred_name=person.preferred_name,
        display_name=person.display_name,
        job_title=person.job_title,
        phone=person.phone,
        contact_email=person.email,
        login_email=account.email if account else None,
        roles=list(dict.fromkeys(body.roles)),
        status=_status(account, now) if account else "no_account",
        must_change_password=account.must_change_password if account else False,
        last_login_at=None,
        account_created_at=account.created_at if account else None,
        archived_at=None,
    )


# ── admin account management ───────────────────────────────────────
#
# Guard rails: you can never target your own account here (self-service
# endpoints exist for that, and it prevents lock-yourself-out mistakes);
# acting on — or granting a role to — a person whose max rank is not
# strictly below the actor's own rank requires the actor to hold the top
# rank (rank management is "strictly below", except at the very top).


def _err(status: int, code: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code})


async def _target_rank(db: DbSession, person_id: uuid.UUID) -> int:
    return (await db.scalar(
        select(func.max(Role.rank))
        .join(PersonRole, PersonRole.role == Role.name)
        .where(PersonRole.person_id == person_id,
               PersonRole.revoked_at.is_(None)))) or 0


def _may_see_device_details(actor: AuthContext, person_id: uuid.UUID,
                            target_max_rank: int) -> bool:
    """Who may read a person's session / remembered-browser details (IPs and
    user agents): users:change, a global actor, and either the person
    themself or a target whose rank the actor can touch."""
    return bool(
        actor.access.can("users", "change") and actor.access.is_global and (
            person_id == actor.person.id
            or can_touch_rank(actor.access.max_rank, target_max_rank)))


async def _actor_can_touch(db: DbSession, actor: AuthContext,
                           person_id: uuid.UUID) -> None:
    target_rank = await _target_rank(db, person_id)
    if not can_touch_rank(actor.access.max_rank, target_rank):
        raise _err(403, "rank_too_low")


async def _require_global(actor: AuthContext) -> None:
    """The "users" resource is visible (per resources.py) to "self"-anchored
    actors too, purely so a per-person override can let an external
    contact see their own /external row via users:view. That visibility
    grant is not scope-aware — a users:change/add/delete override handed
    to a non-global actor would otherwise pass require_permission() here
    and reach these endpoints, which enforce rank only (no row scope) and
    so would let e.g. a worker reset any lower-ranked person's password.
    Every mutating endpoint in this router is therefore global-actor-only,
    full stop."""
    if not actor.access.is_global:
        raise _err(403, "forbidden")


async def _load_target(
    db: DbSession, actor: AuthContext, person_id: uuid.UUID,
) -> tuple[Person, UserAccount, set[str]]:
    await _require_global(actor)
    if person_id == actor.person.id:
        raise _err(403, "cannot_target_self")
    person = await db.get(Person, person_id)
    account = await db.get(UserAccount, person_id)
    if person is None or account is None:
        raise _err(404, "user_not_found")
    target_roles = set(await db.scalars(
        select(PersonRole.role).where(PersonRole.person_id == person_id,
                                      PersonRole.revoked_at.is_(None))))
    await _actor_can_touch(db, actor, person_id)
    return person, account, target_roles


@router.post("/{person_id}/account", status_code=201)
async def create_account(
    person_id: uuid.UUID,
    body: AccountCreateIn,
    db: DbSession,
    actor: AuthContext = require_permission("users", "add"),
) -> dict:
    """Create a login account for an existing person (no-account contacts
    promoted to portal users). `_load_target` doesn't fit here — it
    requires an account row, which is exactly what's missing."""
    await _require_global(actor)
    if not body.invite and not body.temp_password:
        raise _err(422, "login_details_required")
    if body.invite and not email_enabled():
        raise _err(422, "mail_not_configured")
    if not body.invite:
        require_password_length(body.temp_password)
    if person_id == actor.person.id:
        raise _err(403, "cannot_target_self")
    person = await db.get(Person, person_id)
    if person is None:
        raise _err(404, "person_not_found")
    if person.archived_at is not None:
        raise _err(422, "person_archived")
    if await db.get(UserAccount, person_id) is not None:
        raise _err(409, "account_exists")
    await _actor_can_touch(db, actor, person_id)

    account = UserAccount(
        person_id=person.id,
        email=body.login_email,
        created_by=actor.person.id,
    )
    if body.invite:
        account.must_change_password = False
    db.add(account)
    try:
        # the account row must exist before password_history FKs to it
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise _err(409, "email_in_use") from None
    now = datetime.now(UTC)
    if body.invite:
        await invites.send_invite(db, person, account, now=now)
        changes = {"login_email": {"from": None, "to": body.login_email},
                   "invited": {"from": None, "to": True}}
    else:
        await apply_password(db, account, body.temp_password,
                             must_change=body.must_change_password, now=now)
        changes = {"login_email": {"from": None, "to": body.login_email},
                   "must_change_password":
                   {"from": None, "to": body.must_change_password}}
    audit(db, actor_id=actor.person.id, entity_type="user_account",
          entity_id=str(person_id), action="account.create", changes=changes)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise _err(409, "email_in_use") from None
    return {"status": "created"}


def _refuse_kiosk_identity(person: Person) -> None:
    """A move's hidden kiosk identity is not listed under /users, so no
    account action finds it."""
    if person.source == KIOSK_MOVE_SOURCE:
        raise _err(404, "user_not_found")


def _require_mailable(person: Person) -> None:
    """Invite and reset-link emails only go to real, live people. An
    archived person's token would never validate."""
    _refuse_kiosk_identity(person)
    if person.archived_at is not None:
        raise _err(422, "person_archived")


@router.post("/{person_id}/reset-password", status_code=204)
async def reset_password(
    person_id: uuid.UUID,
    body: ResetPasswordIn,
    db: DbSession,
    actor: AuthContext = require_permission("users", "change"),
) -> None:
    require_password_length(body.temp_password)
    person, account, _ = await _load_target(db, actor, person_id)
    _refuse_kiosk_identity(person)
    try:
        await raise_if_reused(db, account, body.temp_password)
    except HTTPException:
        # the refusal tells the admin the guess was one of the user's
        # recent passwords, so it leaves a record like the reset would
        audit(db, actor_id=actor.person.id, entity_type="user_account",
              entity_id=str(person_id), action="password.reset_refused",
              changes={"reason": "password_recently_used"})
        await db.commit()
        raise
    now = datetime.now(UTC)
    await apply_password(db, account, body.temp_password,
                         must_change=body.must_change_password, now=now)
    account.failed_login_count = 0
    account.locked_until = None
    await revoke_all_sessions(db, person_id, "password_change")
    await reset_requests.resolve(
        db, person_id, f"{actor.person.first_name} {actor.person.last_name}")
    audit(db, actor_id=actor.person.id, entity_type="user_account",
          entity_id=str(person_id), action="password.reset",
          changes={"must_change_password":
                   {"from": None, "to": body.must_change_password}})
    await db.commit()


@router.post("/{person_id}/invite", status_code=204)
async def resend_invite(
    person_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("users", "change"),
) -> None:
    """Email a fresh invite link to an account that has never had a
    password. The new token retires the old link."""
    person, account, _ = await _load_target(db, actor, person_id)
    _require_mailable(person)
    if account.disabled_at is not None:
        raise _err(409, "account_disabled")
    if account.password_hash is not None:
        raise _err(409, "not_invited")
    if not email_enabled():
        raise _err(422, "mail_not_configured")
    await invites.send_invite(db, person, account, now=datetime.now(UTC))
    audit(db, actor_id=actor.person.id, entity_type="user_account",
          entity_id=str(person_id), action="account.invite_resent")
    await db.commit()


@router.post("/{person_id}/reset-link", status_code=204)
async def send_reset_link(
    person_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("users", "change"),
) -> None:
    """Email the person the self-service reset link. Their password and
    sessions are untouched until they use it (completing it revokes the
    sessions)."""
    person, account, _ = await _load_target(db, actor, person_id)
    _require_mailable(person)
    if account.disabled_at is not None:
        raise _err(409, "account_disabled")
    if account.password_hash is None:
        raise _err(409, "invited")
    if not email_enabled():
        raise _err(422, "mail_not_configured")
    await invites.send_reset_link(db, person, account, now=datetime.now(UTC))
    audit(db, actor_id=actor.person.id, entity_type="user_account",
          entity_id=str(person_id), action="password.reset_link_sent")
    await db.commit()


@router.post("/{person_id}/disable", status_code=204)
async def disable_account(
    person_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("users", "change"),
) -> None:
    _, account, _ = await _load_target(db, actor, person_id)
    now = datetime.now(UTC)
    account.disabled_at = now
    account.updated_at = now
    await revoke_all_sessions(db, person_id, "account_disabled")
    await biometric.revoke_keys(db, person_id=person_id, reason="account_disabled",
                                actor_id=actor.person.id)
    await push_registrations.drop_for_person(db, person_id, reason="account_disabled")
    audit(db, actor_id=actor.person.id, entity_type="user_account",
          entity_id=str(person_id), action="account.disable")
    await db.commit()


@router.post("/{person_id}/enable", status_code=204)
async def enable_account(
    person_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("users", "change"),
) -> None:
    _, account, _ = await _load_target(db, actor, person_id)
    account.disabled_at = None
    account.failed_login_count = 0
    account.locked_until = None
    account.updated_at = datetime.now(UTC)
    audit(db, actor_id=actor.person.id, entity_type="user_account",
          entity_id=str(person_id), action="account.enable")
    await db.commit()


@router.post("/{person_id}/demote", status_code=204)
async def demote_to_worker(
    person_id: uuid.UUID,
    request: Request,
    db: DbSession,
    actor: AuthContext = require_permission("users", "change"),
) -> None:
    """Someone quit: take away the portal login and every kind of portal
    access in one transaction, but keep the person — badge, RFID, time
    entries, scans and assignments stay, so they remain a worker and can
    be given a login again later with POST /{person_id}/account.

    Two kinds of role survive. The `worker` role is kept (and granted if
    they never had it) because /workers and the worker endpoints key on
    it — without it the person would vanish from the worker lists. Org-
    anchored roles (client/partner contact roles) are kept because they
    grant nothing without a login and they keep the person listed as that
    organization's contact; the contact flows own them. Everything else
    that grants portal access goes: other roles, access groups, per-person
    permission overrides, notification groups (and pending join/leave
    requests), two-factor, trusted browsers, sessions and the account.

    409 `client_worker_conflict` for a client contact who isn't a worker
    yet: one person never holds a client tier and the worker role, so
    staff remove the contact first (access/role_mix.py)."""
    _, account, _ = await _load_target(db, actor, person_id)
    try:
        now = datetime.now(UTC)
        login_email = account.email

        active_roles = set(await db.scalars(
            select(PersonRole.role).where(PersonRole.person_id == person_id,
                                          PersonRole.revoked_at.is_(None))))
        role_rows = {r.name: r for r in await db.scalars(
            select(Role).where(Role.name.in_(active_roles)))}
        revoke = sorted(
            name for name in active_roles
            if name != "worker"
            and (role_rows.get(name) is None
                 or role_rows[name].scope_anchor not in ORG_ANCHORS))
        worker_granted = "worker" not in active_roles
        if worker_granted:
            # a client contact can't also be a worker: 409, before any write
            await assert_no_client_worker_mix(db, person_id, "worker")
        access_groups = sorted(await db.scalars(
            select(AccessGroup.name)
            .join(AccessGroupMember, AccessGroupMember.group_id == AccessGroup.id)
            .where(AccessGroupMember.person_id == person_id)))
        notification_groups = sorted(await db.scalars(
            select(NotificationGroup.name)
            .join(NotificationGroupMember,
                  NotificationGroupMember.group_id == NotificationGroup.id)
            .where(NotificationGroupMember.person_id == person_id)))
        # Overrides are applied by resolve_access ahead of roles, so an
        # allow=True row left behind would quietly come back if the person
        # were given a login again.
        overrides = [
            {"resource": o.resource, "action": o.action, "allow": o.allow}
            for o in await db.scalars(
                select(PermissionOverride)
                .where(PermissionOverride.person_id == person_id)
                .order_by(PermissionOverride.resource, PermissionOverride.action))]
        pending_requests = list(await db.scalars(
            select(NotificationMembershipRequest)
            .where(NotificationMembershipRequest.person_id == person_id,
                   NotificationMembershipRequest.status == "pending")))

        await totp_service.reset(db, account, actor_id=actor.person.id, ip=client_ip(request))
        if revoke:
            await db.execute(
                update(PersonRole)
                .where(PersonRole.person_id == person_id, PersonRole.role.in_(revoke),
                       PersonRole.revoked_at.is_(None))
                .values(revoked_at=now, revoked_by=actor.person.id, updated_at=now))
        if worker_granted:
            db.add(PersonRole(person_id=person_id, role="worker",
                              granted_by=actor.person.id))
        await db.execute(delete(AccessGroupMember).where(AccessGroupMember.person_id == person_id))
        await db.execute(delete(PermissionOverride)
                         .where(PermissionOverride.person_id == person_id))
        await db.execute(delete(NotificationGroupMember)
                         .where(NotificationGroupMember.person_id == person_id))
        for req in pending_requests:
            req.status = "cancelled"
            await resolve_copies(db, req.id, "cancelled", None)
        # auth_sessions.person_id -> user_accounts.person_id has no ON DELETE
        # CASCADE (unlike password_history/trusted_devices), so the session
        # rows would block the account delete below; delete them outright
        # (which also signs the person out everywhere).
        await db.execute(delete(AuthSession).where(AuthSession.person_id == person_id))
        # biometric_keys cascade only on a person delete, not on this account
        # delete, so the keys must be revoked explicitly (and audited).
        await biometric.revoke_keys(db, person_id=person_id, reason="demoted",
                                    actor_id=actor.person.id, ip=client_ip(request))
        await push_registrations.drop_for_person(db, person_id, reason="demoted")
        await db.delete(account)   # password_history cascades

        # every role goes, hidden ones too, but the audit row names none of
        # them (nor an override on a hidden resource)
        hidden_res = hidden_resources()
        audit(db, actor_id=actor.person.id, entity_type="user_account",
              entity_id=str(person_id), action="account.demote",
              changes={"login_email": login_email, "roles": shown_role_names(revoke),
                       "worker_granted": worker_granted,
                       "access_groups": access_groups,
                       "notification_groups": notification_groups,
                       "overrides": [o for o in overrides
                                     if o["resource"] not in hidden_res],
                       "pending_requests_cancelled": len(pending_requests)},
              ip=client_ip(request))
        await db.commit()
    except IntegrityError:
        # A sign-in racing the session delete can insert a new auth_sessions
        # row that then blocks the account delete; ask the caller to retry.
        await db.rollback()
        raise _err(409, "retry") from None


@router.post("/{person_id}/unlock", status_code=204)
async def unlock_account(
    person_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("users", "change"),
) -> None:
    _, account, _ = await _load_target(db, actor, person_id)
    account.locked_until = None
    account.failed_login_count = 0
    account.updated_at = datetime.now(UTC)
    audit(db, actor_id=actor.person.id, entity_type="user_account",
          entity_id=str(person_id), action="account.unlock")
    await db.commit()


@router.post("/{person_id}/totp/reset", status_code=204)
async def reset_totp(
    person_id: uuid.UUID,
    request: Request,
    db: DbSession,
    actor: AuthContext = require_permission("users", "change"),
) -> None:
    """Forget their authenticator, backup codes and trusted browsers; they
    enroll again at their next sign-in if policy requires it."""
    _, account, _ = await _load_target(db, actor, person_id)
    await totp_service.reset(db, account, actor_id=actor.person.id, ip=client_ip(request))
    await db.commit()


@router.put("/{person_id}/totp-required", status_code=204)
async def set_totp_required(
    person_id: uuid.UUID,
    body: TotpRequiredIn,
    request: Request,
    db: DbSession,
    actor: AuthContext = require_permission("users", "change"),
) -> None:
    _, account, _ = await _load_target(db, actor, person_id)
    if account.totp_required != body.required:
        audit(db, actor_id=actor.person.id, entity_type="user_account",
              entity_id=str(person_id), action="totp.required_set", ip=client_ip(request),
              changes={"totp_required": {"from": account.totp_required, "to": body.required}})
        account.totp_required = body.required
        account.updated_at = datetime.now(UTC)
    await db.commit()


@router.put("/{person_id}/roles", response_model=list[str])
async def set_roles(
    person_id: uuid.UUID,
    body: RolesUpdateIn,
    db: DbSession,
    actor: AuthContext = require_permission("access", "change"),
) -> list[str]:
    _, _, current = await _load_target(db, actor, person_id)
    desired = set(body.roles)
    hidden = hidden_roles()

    # Need scope_anchor for `current` roles too (not just `desired`) so the
    # revoke step below can tell org-anchored grants apart from global ones.
    role_rows = {r.name: r for r in await db.scalars(
        select(Role).where(Role.name.in_(desired | current or {""})))}
    for name in desired:
        role = role_rows.get(name)
        # a hidden role (learning_admin while Learning is off) can't be
        # given, but one the person holds may come back in the payload
        if role is None or (name in hidden and name not in current):
            raise _err(422, "unknown_role")
        if role.scope_anchor in ("client", "partner"):
            raise _err(422, "role_requires_org")
        if name not in current and not can_touch_rank(
                actor.access.max_rank, role.rank):
            raise _err(403, "rank_too_low")

    # Org-anchored grants (client/partner contacts) are managed entirely
    # through the org-contact flows, not here — `desired` can never
    # legally contain one (rejected above), so plain `current - desired`
    # would silently revoke a person's untouched contact-role grant just
    # because this call's payload only carries their non-org-anchored
    # roles. apply_global_roles excludes client/partner-anchored roles
    # from what's eligible for revocation via this endpoint.
    #
    # The editor can't see hidden roles, so the ones the person holds are
    # kept whatever the payload says, and the audit and reply don't name them.
    desired |= current & hidden
    await apply_global_roles(db, actor_id=actor.person.id, person_id=person_id,
                             desired=desired, role_rows=role_rows)
    audit(db, actor_id=actor.person.id, entity_type="person",
          entity_id=str(person_id), action="role.set",
          changes={"roles": {"from": sorted(shown_role_names(current)),
                             "to": sorted(shown_role_names(desired))}})
    await db.commit()
    return sorted(shown_role_names(desired))


@router.put("/{person_id}/access-groups", response_model=AccessGroupsOut)
async def set_access_groups(
    person_id: uuid.UUID,
    body: AccessGroupsUpdateIn,
    db: DbSession,
    actor: AuthContext = require_permission("access", "change"),
) -> AccessGroupsOut:
    """Person-centered group membership: the full desired set, diffed.
    Same rank rules as PUT /access/groups/{id}/members, one audit row on
    the person instead of one per group."""
    await _load_target(db, actor, person_id)
    desired = set(body.group_ids)
    try:
        diff = await apply_groups(db, actor_id=actor.person.id,
                                  person_id=person_id, desired=desired)
    except KeyError:
        raise _err(404, "group_not_found")
    if diff is not None:
        audit(db, actor_id=actor.person.id, entity_type="person",
              entity_id=str(person_id), action="access_groups.set",
              changes={"groups": diff})
        await db.commit()
    return AccessGroupsOut(group_ids=sorted(desired, key=str))


@router.post("/{person_id}/sessions/revoke-all", status_code=204)
async def revoke_all_user_sessions(
    person_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("users", "change"),
) -> None:
    """Sign the person out everywhere without disabling them: sessions,
    biometric keys, remembered browsers and their phones' push registrations
    (a push key works with no session)."""
    await _load_target(db, actor, person_id)
    await revoke_all_sessions(db, person_id, "admin")
    await biometric.revoke_keys(db, person_id=person_id, reason="admin",
                                actor_id=actor.person.id)
    await push_registrations.drop_for_person(db, person_id, reason="admin")
    await totp_service.revoke_trust(db, person_id)
    audit(db, actor_id=actor.person.id, entity_type="auth",
          entity_id=str(person_id), action="session.revoke_all", changes={})
    await db.commit()


@router.get("/{person_id}/trusted-browsers", response_model=TrustedBrowsersOut)
async def list_user_trusted_browsers(
    person_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("users", "view"),
) -> TrustedBrowsersOut:
    """The browsers that skip this person's two-factor code, newest first.
    The user agents are as sensitive as the sessions block on the detail, so
    the same gate applies: users:change, a global actor, and the person
    themself or a target whose rank the actor can touch (403 otherwise)."""
    await _visible_user(db, actor, person_id)
    if not _may_see_device_details(actor, person_id, await _target_rank(db, person_id)):
        raise _err(403, "forbidden")
    return TrustedBrowsersOut(
        trust_days=get_settings().totp_trust_days,
        browsers=[TrustedBrowserOut.model_validate(r, from_attributes=True)
                  for r in await totp_service.list_trust(db, person_id)])


@router.delete("/{person_id}/trusted-browsers/{trusted_id}", status_code=204)
async def forget_user_trusted_browser(
    person_id: uuid.UUID,
    trusted_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("users", "change"),
) -> None:
    """Make one of their remembered browsers ask for the code again."""
    await _load_target(db, actor, person_id)
    if not await totp_service.forget_trust(db, person_id, trusted_id):
        raise _err(404, "trusted_browser_not_found")
    audit(db, actor_id=actor.person.id, entity_type="user_account",
          entity_id=str(person_id), action="totp.trust_forget",
          changes={"trusted_browser_id": str(trusted_id)})
    await db.commit()


@router.delete("/{person_id}/trusted-browsers", status_code=204)
async def forget_all_user_trusted_browsers(
    person_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("users", "change"),
) -> None:
    """Make all of their remembered browsers ask for the code again."""
    await _load_target(db, actor, person_id)
    count = len(await totp_service.list_trust(db, person_id))
    await totp_service.revoke_trust(db, person_id)
    if count:
        audit(db, actor_id=actor.person.id, entity_type="user_account",
              entity_id=str(person_id), action="totp.trust_forget_all",
              changes={"count": count})
    await db.commit()


@router.get("/{person_id}/biometric-keys", response_model=list[BiometricKeyOut])
async def list_user_biometric_keys(
    person_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("users", "view"),
) -> list[BiometricKeyOut]:
    """Their live biometric sign-in keys, newest first. Gated like the
    remembered browsers: the route needs users:view, and the list itself
    needs users:change, a global actor, and the person themself or a
    target whose rank the actor can touch (403 forbidden otherwise)."""
    await _visible_user(db, actor, person_id)
    if not _may_see_device_details(actor, person_id, await _target_rank(db, person_id)):
        raise _err(403, "forbidden")
    return [BiometricKeyOut(**row) for row in await biometric.list_live_keys(db, person_id)]


@router.delete("/{person_id}/biometric-keys/{key_id}", status_code=204)
async def forget_user_biometric_key(
    person_id: uuid.UUID,
    key_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("users", "change"),
) -> None:
    """Forget one of their biometric keys (reason `forgotten`): that phone
    asks for the password again."""
    await _load_target(db, actor, person_id)
    key = await biometric.live_key_by_id(db, person_id, key_id)
    if key is None:
        raise _err(404, "biometric_key_not_found")
    device_id = key.device_id
    await biometric.revoke_keys(db, person_id=person_id, key_id=key_id,
                                reason="forgotten", actor_id=actor.person.id)
    audit(db, actor_id=actor.person.id, entity_type="user_account",
          entity_id=str(person_id), action="biometric_forget",
          changes={"key_id": str(key_id), "device_id": str(device_id)})
    await db.commit()


@router.delete("/{person_id}/biometric-keys", status_code=204)
async def forget_all_user_biometric_keys(
    person_id: uuid.UUID,
    db: DbSession,
    actor: AuthContext = require_permission("users", "change"),
) -> None:
    """Forget every biometric key of theirs (reason `forgotten`)."""
    await _load_target(db, actor, person_id)
    count = await biometric.revoke_keys(db, person_id=person_id, reason="forgotten",
                                        actor_id=actor.person.id)
    if count:
        audit(db, actor_id=actor.person.id, entity_type="user_account",
              entity_id=str(person_id), action="biometric_forget_all",
              changes={"count": count})
    await db.commit()


@router.patch("/{person_id}/profile", response_model=PersonDetail)
async def admin_update_profile(
    person_id: uuid.UUID,
    body: ProfileUpdateIn,
    db: DbSession,
    actor: AuthContext = require_permission("users", "change"),
) -> PersonDetail:
    person, _, _ = await _load_target(db, actor, person_id)
    data = body.model_dump(exclude_unset=True)
    for required in ("first_name", "last_name", "country"):
        if required in data and data[required] is None:
            raise _err(422, f"{required}_required")
    fields = list(data.keys())
    before = snapshot(person, fields)
    for field, value in data.items():
        setattr(person, field, value)
    person.updated_at = datetime.now(UTC)
    changes = diff(before, snapshot(person, fields))
    if changes:
        audit(db, actor_id=actor.person.id, entity_type="person",
              entity_id=str(person_id), action="update",
              changes=changes)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise _err(409, "email_in_use") from None
    out = PersonDetail.model_validate(person)
    out.avatar_url = presign_get(person.avatar_key)
    return out
