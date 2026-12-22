"""FastAPI dependencies: DB session, current user, permission guards."""

import ipaddress
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from serversherpa.access.defaults import GATE_BYPASS_RANK, SUPER_ADMIN_RANK
from serversherpa.access.resolver import AccessInfo, resolve_access
from serversherpa.config import get_settings, learning_on
from serversherpa.db.engine import get_db
from serversherpa.db.models import AuthSession, Device, Person, UserAccount
from serversherpa.security.tokens import TokenError, decode_access_token
from serversherpa.services import station_keys
from serversherpa.services.auth import lost_its_move
from serversherpa.services.kiosk_registration import registration_state
from serversherpa.services.password_policy import (
    PasswordReused,
    assert_not_reused,
    expires_at,
    length_problem,
    load_policy,
)

_bearer = HTTPBearer(auto_error=False)

DbSession = Annotated[AsyncSession, Depends(get_db)]


@dataclass
class AuthContext:
    person: Person
    account: UserAccount
    roles: list[str]
    session: AuthSession
    access: AccessInfo


def _unauthorized(code: str) -> HTTPException:
    return HTTPException(status_code=401, detail={"code": code},
                         headers={"WWW-Authenticate": "Bearer"})


async def authenticate_token(db: AsyncSession, token: str) -> AuthContext:
    """Validate an access token end-to-end (JWT, live session, active
    account) and build the AuthContext. Raises the same 401s as
    get_current_user — the WS route maps them to close codes."""
    settings = get_settings()
    try:
        claims = decode_access_token(
            token, secret=settings.jwt_secret.get_secret_value())
    except TokenError:
        raise _unauthorized("invalid_token") from None

    # the session must still be live — this makes admin revocation and
    # logout take effect within one access-token lifetime, not eventually
    session = await db.get(AuthSession, uuid.UUID(claims["sid"]))
    if (
        session is None
        or session.revoked_at is not None
        or session.expires_at <= datetime.now(UTC)
        or lost_its_move(session)
    ):
        raise _unauthorized("session_ended")

    account = await db.scalar(
        select(UserAccount)
        .options(joinedload(UserAccount.person))
        .where(UserAccount.person_id == uuid.UUID(claims["sub"]))
    )
    if (
        account is None
        or account.disabled_at is not None
        or account.person.archived_at is not None
    ):
        raise _unauthorized("account_disabled")

    access = await resolve_access(db, account.person_id)
    return AuthContext(
        person=account.person, account=account, roles=access.role_names,
        session=session, access=access,
    )


# A kiosk login (POST /auth/login with client="kiosk") and a kiosk
# pairing claim are both exempt from the 2FA challenge, and "kiosk" is
# self-asserted — anyone holding a password can send it. So the session
# they mint is worth no more than a kiosk: the routes the kiosk apps
# actually call, and nothing else. `/auth/me` is allowed (self-scoped, and
# the caller already proved the password) but its sub-paths (preferences,
# password, sessions) are not. Neither is `/auth/totp/*`: a kiosk session
# must not enroll, verify, or regenerate backup codes for the account it
# never challenged. The three sign-in lifecycle routes never run the
# gate (they authenticate by cookie or body, not by bearer token) — they
# are listed so the allowlist reads as the complete kiosk surface.
KIOSK_SESSION_PREFIXES = ("/kiosk/",)
KIOSK_SESSION_PATHS = frozenset({
    "/auth/login", "/auth/refresh", "/auth/logout", "/auth/me",
    "/system/status",
})


def enforce_session_scope(request: Request, user: AuthContext) -> None:
    """A kiosk login is exempt from 2FA, so its session must be worth no
    more than a kiosk: only the kiosk routes and the sign-in lifecycle."""
    if user.session.client != "kiosk":
        return
    path = request.url.path
    if path in KIOSK_SESSION_PATHS or path.startswith(KIOSK_SESSION_PREFIXES):
        return
    raise HTTPException(status_code=403, detail={"code": "kiosk_session"})


MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
# Never frozen: sign-in/out/refresh/password/preferences/session revocation,
# forgetting your own remembered browsers,
# and the admin toggle itself — whoever could turn read-only on can always
# turn it off. Everything else under /auth/me (profile edits) freezes like
# any other write. /kiosk/pair* is a sign-in (approve/deny on the phone) —
# never frozen. /kiosk/heartbeat is NOT exempt.
#
# /kiosk/printer-events is exempt for a different reason: the printer was
# already factory reset out in the warehouse, and the only thing this call
# writes is the append-only audit row that records it. Refusing it during a
# maintenance freeze would not undo the reset — it would just lose the
# trail the feature exists to create. Contrast /kiosk/scans and
# /kiosk/timeclock/*, which stay frozen because their writes are real data
# the kiosk can hold onto and retry once the freeze lifts.
READ_ONLY_EXEMPT_PATHS = frozenset({
    "/auth/login", "/auth/refresh", "/auth/logout",
    "/auth/me/preferences", "/auth/me/password", "/system/admin",
    "/kiosk/printer-events",
    "/auth/totp/verify", "/auth/totp/enroll/start", "/auth/totp/enroll/confirm",
    "/auth/totp/backup-codes/regenerate",
    # forget-all remembered browsers (self-service): closing a hole, like
    # revoking a session. The admin /users/{id}/trusted-browsers stay frozen.
    "/auth/me/trusted-browsers",
    # a read made through POST (a batch of asset ids): a freeze mustn't
    # blank every image on every wiki page
    "/wiki/assets/urls",
    # the same for the label builder: an image element's gray raster, read
    # through POST (a box to fit the picture to) and never stored
    "/labels/images/raster",
    # renders one mock-data test label and stores nothing: a Label Station's
    # setup must still be able to print a test label during a freeze
    "/kiosk/labels/test-render",
    # the same for the portal's printer tools: a test print of any active
    # ZPL template, rendered and stored nowhere
    "/labels/test-render",
    # and the portal's factory reset report, exempt for the same reason as
    # /kiosk/printer-events above: the reset already happened
    "/labels/printer-events",
    # biometric sign-in is a sign-in, like /kiosk/pair*: the card's challenge
    # and the signed answer (both unauthenticated, so listed for
    # completeness). DELETE /kiosk/biometric forgets the caller's own key
    # (closing a hole, like forgetting a remembered browser). Enroll and its
    # challenge stay frozen.
    "/kiosk/biometric/challenge", "/kiosk/biometric/sign-in", "/kiosk/biometric",
    # my biometric keys, listed and forgotten one at a time (the prefix
    # below), exactly as my remembered browsers are. The admin
    # /users/{id}/biometric-keys and /devices/{id}/biometric stay frozen.
    "/auth/me/biometric-keys",
    # the learn site's sign-in and sign-out (code and link are public, so
    # listed for completeness): a learn session's writes freeze like any
    # other (learning/sessions.learn_actor)
    "/learn/auth/code", "/learn/auth/link", "/learn/auth/logout",
    # matching rules: a check or a test run reads a flow and the test set and stores nothing
    "/devtools/matching-rules/check", "/devtools/matching-rules/test-run",
})
READ_ONLY_EXEMPT_PREFIXES = ("/auth/me/sessions/", "/auth/me/trusted-browsers/",
                             "/auth/me/biometric-keys/", "/kiosk/pair")
# Paths with an id in them. `POST /wiki/nodes/{id}/view` is telemetry, not
# a state change: the route answers 204 during a freeze and simply doesn't
# count the view, so a reader opening a page never sees a read-only error.
READ_ONLY_EXEMPT_PATTERNS = (re.compile(r"/wiki/nodes/[^/]+/view"),)


def _read_only_exempt(path: str) -> bool:
    return (path in READ_ONLY_EXEMPT_PATHS or path.startswith(READ_ONLY_EXEMPT_PREFIXES)
            or any(p.fullmatch(path) for p in READ_ONLY_EXEMPT_PATTERNS))


async def enforce_read_only(db: AsyncSession, request: Request,
                            user: AuthContext) -> None:
    """Read-only maintenance mode: reject mutating calls from everyone but
    developers with 423. Only mutating methods pay the one-row lookup."""
    if "developer" in user.roles:
        return
    await enforce_read_only_config(db, request)


async def enforce_read_only_config(db: AsyncSession, request: Request) -> None:
    """The read-only check without a person: for routes authenticated some
    other way (the station key). Same 423 `read_only_mode` as above."""
    if (request.method not in MUTATING_METHODS
            or _read_only_exempt(request.url.path)):
        return
    from serversherpa.system.admin_config import read_admin_config

    cfg = await read_admin_config(db)
    if cfg["read_only"]:
        raise HTTPException(
            status_code=423,
            detail={"code": "read_only_mode",
                    "message": cfg["read_only_message"]})


# A session that owes a password change (a temp password, or a password
# already expired at sign-in) must be able to finish the auth lifecycle and
# change its own password, and nothing else — same auth-lifecycle set
# read-only mode exempts, plus GET /auth/me (so the portal can render the
# "you must change your password" screen) and GET /auth/me/sessions (self-
# scoped list of what DELETE /auth/me/sessions/{id} lets it revoke) since
# neither is a mutating route and so isn't already covered by
# READ_ONLY_EXEMPT_PATHS. The self-service remembered-browser DELETEs are
# inherited from that set: forgetting a browser only touches the person's
# own rows and only makes sign-in stricter, like revoking a session.
# `/system/admin` is deliberately NOT inherited:
# read-only exempts it because whoever can turn read-only on can turn it
# off, which says nothing about a temp-password admin session. Neither is
# `/kiosk/printer-events` or its portal twin `/labels/printer-events`:
# read-only exempts them so an already-performed reset still gets recorded,
# which likewise says nothing about a session that has not finished signing
# in. Nor are the four `/auth/totp/*` sign-in
# routes: they're in READ_ONLY_EXEMPT_PATHS for the sign-in lifecycle during
# a maintenance freeze, but a temp-password session must still change its
# password before it can enroll in 2FA or regenerate backup codes from My
# Profile. This subtraction only bites a signed-in session that owes a
# change (password_change_owed); the enroll/verify challenge path is
# unaffected either way because a challenge holder has no session at all —
# totp_actor never calls enforce_forced_password_change for it. Nor are
# `/wiki/assets/urls`, `/labels/images/raster` and `/labels/test-render`:
# read-only exempts those reads-through-POST so a freeze doesn't blank every
# wiki image or badge picture or stop a test print, which is not part of
# signing in either.
FORCED_CHANGE_EXEMPT_PATHS = (
    (READ_ONLY_EXEMPT_PATHS - {
        "/system/admin", "/kiosk/printer-events", "/labels/printer-events",
        "/auth/totp/verify", "/auth/totp/enroll/start",
        "/auth/totp/enroll/confirm", "/auth/totp/backup-codes/regenerate",
        "/wiki/assets/urls", "/labels/images/raster", "/labels/test-render",
    })
    | {"/auth/me", "/auth/me/sessions"}
)
FORCED_CHANGE_EXEMPT_PREFIXES = READ_ONLY_EXEMPT_PREFIXES


def _forced_change_exempt(path: str) -> bool:
    return (path in FORCED_CHANGE_EXEMPT_PATHS
            or path.startswith(FORCED_CHANGE_EXEMPT_PREFIXES))


def session_started_at(session: AuthSession) -> datetime:
    """When this session's family signed in. Every session gets an
    absolute deadline of sign-in + session_ttl_seconds, and refresh
    rotation copies that deadline to the new row without extending it
    (services/auth.py), so the deadline minus the TTL recovers the
    sign-in time with no extra query — unlike created_at, which is
    stamped fresh on every rotated row."""
    deadline = session.expires_at
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=UTC)
    return deadline - timedelta(seconds=get_settings().session_ttl_seconds)


async def password_change_owed(db: AsyncSession, user: AuthContext) -> bool:
    """True when this session may do nothing but change its password: a
    temporary password (must_change_password=True), or a password that
    had ALREADY expired when this session signed in. Anchoring expiry to
    the sign-in time keeps the policy's promise that nobody is cut off
    mid-session — a session that began before the password expired keeps
    working until it ends — while a session that signed in with an
    expired password is held to the change screen server-side, not only
    in the portal and kiosk UIs. Changing the password moves
    password_updated_at to now, which lifts the block at once in the same
    session."""
    if user.account.must_change_password:
        return True
    policy = await load_policy(db)
    if not policy.enabled:
        return False
    due = expires_at(policy, user.account)
    return due is not None and due <= session_started_at(user.session)


async def enforce_forced_password_change(db: AsyncSession, request: Request,
                                         user: AuthContext) -> None:
    """Server-side mirror of the portal's forced-change screen: a session
    that owes a password change (a temp password, or a password that was
    already expired when the session signed in — see
    password_change_owed) can reach only the auth-lifecycle routes and
    the self password-change route; every other route 403s until the
    password is changed. Previously this was enforced only in the portal
    UI, so such a session could drive the API directly and never be
    forced to change it. Exempt paths return before any lookup; the
    policy costs one system_config read per non-exempt request (the same
    precedent as enforce_read_only)."""
    if _forced_change_exempt(request.url.path):
        return
    if await password_change_owed(db, user):
        raise HTTPException(status_code=403,
                            detail={"code": "password_change_required"})


async def get_current_user(
    request: Request,
    db: DbSession,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> AuthContext:
    if credentials is None:
        raise _unauthorized("missing_token")
    return await authenticate_request(db, request, credentials.credentials)


async def authenticate_request(db: AsyncSession, request: Request, token: str) -> AuthContext:
    """The whole bearer-session check for `request`: the token, kiosk
    session scope, a forced password change, and read-only mode. Shared by
    get_current_user and routes that also accept another credential (the
    kiosk sound routes take a session or a station key)."""
    user = await authenticate_token(db, token)
    enforce_session_scope(request, user)
    await enforce_forced_password_change(db, request, user)
    await enforce_read_only(db, request, user)
    return user


CurrentUser = Annotated[AuthContext, Depends(get_current_user)]


def require_permission(resource: str, action: str):
    """Route guard: require an effective (resource, action) permission."""

    async def guard(user: CurrentUser) -> AuthContext:
        if not user.access.can(resource, action):
            raise HTTPException(status_code=403, detail={"code": "forbidden"})
        return user

    return Depends(guard)


async def learning_route() -> None:
    """Router guard for every Learning route: with Learning off, a plain
    404 `{"detail": "Not Found"}`, the same as an unknown path. An app built
    with Learning off leaves these routers out (app.create_app); this
    covers one built while Learning was on. Runs before any other
    dependency of the route, so auth and validation never answer first."""
    if not learning_on():
        raise HTTPException(status_code=404)


LEARNING_ROUTE = Depends(learning_route)


def ensure_kiosk_data_allowed(actor: AuthContext) -> None:
    """403 `forbidden` unless the actor holds kiosk:view and has no client
    group limits. The kiosk routes that hand out roster or asset data (or a
    key or password that would reach it) apply no group rule, so a person
    whose `access.restricted_clients()` is non-empty (an individual, or a
    viewer with chips) never gets them, however they came to hold
    kiosk:view: a legacy worker role, a cloned role, an override. Station
    key and device-only routes have no person and don't come here.
    Spec: docs/superpowers/specs/2026-11-10-client-groups-design.md"""
    if not actor.access.can("kiosk", "view") or actor.access.restricted_clients():
        raise HTTPException(status_code=403, detail={"code": "forbidden"})


def require_kiosk_data():
    """Route guard: kiosk:view and no client group limits
    (`ensure_kiosk_data_allowed`)."""

    async def guard(user: CurrentUser) -> AuthContext:
        ensure_kiosk_data_allowed(user)
        return user

    return Depends(guard)


def require_rank(min_rank: int):
    """Route guard: require the actor's highest role rank to be at least
    `min_rank` (e.g. SUPER_ADMIN_RANK). It checks rank only — pair it with
    require_permission for the action itself."""

    async def guard(user: CurrentUser) -> AuthContext:
        if user.access.max_rank < min_rank:
            raise HTTPException(status_code=403,
                                detail={"code": "forbidden", "min_rank": min_rank})
        return user

    return Depends(guard)


def ensure_super_admin(actor: AuthContext) -> None:
    """403 `forbidden` unless the actor is a super admin or above: global
    access and a highest role rank of at least SUPER_ADMIN_RANK. Unlike
    require_rank, a high-ranked role anchored to a client or partner does
    not qualify. Called in the route body, after require_permission (System ›
    Processes, the notification delivery log)."""
    if not actor.access.is_global or actor.access.max_rank < SUPER_ADMIN_RANK:
        raise HTTPException(status_code=403, detail={"code": "forbidden"})


def ensure_admin(actor: AuthContext) -> None:
    """403 `forbidden` unless the actor is an admin or above: global access
    and a highest role rank of at least GATE_BYPASS_RANK. The gate of System ›
    Notifications › Defaults, and the same rule as `require_bulk_rank` (Bulk
    Actions). Like ensure_super_admin, a high-ranked role anchored to a client
    or partner does not qualify. Called in the route body, after
    require_permission."""
    if not actor.access.is_global or actor.access.max_rank < GATE_BYPASS_RANK:
        raise HTTPException(status_code=403, detail={"code": "forbidden"})


def require_password_length(password: str) -> None:
    """One policy gate for every password the API accepts. The schemas keep
    only a non-empty floor — the real bar lives in settings so ops can
    raise it without a deploy (password_policy.length_problem)."""
    min_length = length_problem(password)
    if min_length is not None:
        raise HTTPException(
            status_code=422,
            detail={"code": "password_too_short", "min_length": min_length})


async def raise_if_reused(db, account, password: str) -> None:
    """The reuse rule for every password the API accepts on an EXISTING
    account (self-change, admin reset). New accounts have no history."""
    try:
        await assert_not_reused(db, await load_policy(db), account, password)
    except PasswordReused as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "password_recently_used", "count": exc.count}) from None


def client_ip(request: Request) -> str | None:
    """Real client IP. Caddy (our only proxy) sets X-Forwarded-For."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


def rate_limit_ip(request: Request) -> str:
    """The address an unauthenticated abuse cap should key on. Caddy (our
    only proxy) APPENDS the real client to X-Forwarded-For, so the
    rightmost entry is the one it wrote and the leftmost is whatever the
    caller typed; the header is honored only when the direct peer is the
    proxy on this box (loopback or a private network). Never None: an
    unattributable caller shares one 'unknown' bucket."""
    peer = request.client.host if request.client else None
    forwarded = request.headers.get("x-forwarded-for")
    if peer and forwarded:
        try:
            peer_addr = ipaddress.ip_address(peer)
        except ValueError:
            peer_addr = None
        if peer_addr is not None and (peer_addr.is_loopback or peer_addr.is_private):
            rightmost = forwarded.split(",")[-1].strip()
            if rightmost:
                try:
                    ipaddress.ip_address(rightmost)
                except ValueError:
                    return peer or "unknown"
                return rightmost
    return peer or "unknown"


@dataclass
class TotpActor:
    """Who is calling a 2FA endpoint: a half-signed-in challenge holder
    (purpose "verify"/"enroll", no session) or a signed-in user (purpose
    None)."""

    account: UserAccount
    purpose: str | None
    user: AuthContext | None


async def totp_actor(
    request: Request,
    db: DbSession,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    x_totp_challenge: Annotated[str | None, Header()] = None,
) -> TotpActor:
    if x_totp_challenge:
        from serversherpa.services.totp import decode_challenge_token

        try:
            person_id, purpose = decode_challenge_token(x_totp_challenge)
        except TokenError:
            raise _unauthorized("invalid_challenge") from None
        account = await db.scalar(
            select(UserAccount).options(joinedload(UserAccount.person))
            .where(UserAccount.person_id == person_id))
        if (account is None or account.disabled_at is not None
                or account.person.archived_at is not None):
            raise _unauthorized("account_disabled")
        # the token must still describe the account: an enroll token is
        # spent once enrolled, a verify token is void once reset
        enrolled = account.totp_confirmed_at is not None
        if (purpose == "verify") != enrolled:
            raise _unauthorized("invalid_challenge")
        return TotpActor(account=account, purpose=purpose, user=None)
    if credentials is None:
        raise _unauthorized("missing_token")
    user = await authenticate_token(db, credentials.credentials)
    # totp_actor authenticates outside get_current_user, so it applies the
    # same scope gate: no /auth/totp/* route is in the kiosk allowlist.
    enforce_session_scope(request, user)
    await enforce_forced_password_change(db, request, user)
    await enforce_read_only(db, request, user)
    return TotpActor(account=user.account, purpose=None, user=user)


TotpChallengeOrUser = Annotated[TotpActor, Depends(totp_actor)]


async def station_device(
    request: Request, db: AsyncSession, serial: str, *,
    types: tuple[str, ...] = station_keys.UPLOAD_STATION_TYPES,
) -> Device:
    """The kiosk Device `serial` when the request carries its station key
    (`Authorization: Station <key>`) and the kiosk is still a station laptop
    (RFID, Label, Time Clock or Dock). A bad, missing or revoked key, or a kiosk
    that is no longer a station laptop, is one 401 `station_key_invalid`.
    The key is never logged.

    `types` scopes the route: a valid key on a registered kiosk whose
    station type is not in it is a 403 `wrong_station_type`, and the key is
    kept (the default, RFID, Label and Dock, is the scan-upload routes; a Time
    Clock key is refused there).

    A matching key on a kiosk whose registration has lapsed (or was never
    made) is a 403 `kiosk_not_registered`, and the key is kept: renewing on
    Kiosk Devices brings uploads back with no sign-in. A wrong key never
    reaches this check, so it learns nothing about registration.

    Requesting Clear Setup revokes the key at once (an unattended laptop
    sends no heartbeats), so this refusal is the only reply such a laptop
    gets: while a Clear Setup is pending for `serial`'s kiosk, the 401 for
    a refused `Station` key also carries its opaque id (`clear_setup`) and
    nothing else about the device, and the laptop clears its setup (spec
    §3.3)."""
    scheme, _, raw = (request.headers.get("authorization") or "").partition(" ")
    raw = raw.strip()
    if not (scheme == "Station" and raw):
        raise _unauthorized("station_key_invalid")
    device = await station_keys.verify(db, serial, raw)
    if device is None:
        exc = _unauthorized("station_key_invalid")
        pending = await db.scalar(select(Device.setup_clear_id).where(
            Device.serial == serial, Device.device_type == "kiosk"))
        if pending is not None:
            exc.detail = {"code": "station_key_invalid", "clear_setup": str(pending)}
        raise exc
    if registration_state(device.token_expires_at, datetime.now(UTC)) not in ("ok", "soon"):
        raise HTTPException(status_code=403, detail={"code": "kiosk_not_registered"})
    if device.station_type not in types:
        raise HTTPException(status_code=403, detail={"code": "wrong_station_type"})
    return device
