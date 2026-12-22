"""Kiosk — the scanning-floor app's own endpoints: 'link with phone'
pairing (unauthenticated on the kiosk side, kiosk:view-gated on the
phone side) and, in Task 4, the signed-in heartbeat that upserts the
kiosk's Device row. Design:
docs/superpowers/specs/2026-09-13-kiosk-web-design.md"""

import hashlib
import ipaddress
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

from argon2 import PasswordHasher
from botocore.exceptions import ClientError
from fastapi import APIRouter, HTTPException, Query, Request, Response
from sqlalchemy import case, exists, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, joinedload
from starlette.datastructures import FormData
from starlette.datastructures import UploadFile as StarletteUploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from serversherpa.access.defaults import GATE_BYPASS_RANK
from serversherpa.access.resolver import resolve_access
from serversherpa.api.deps import (
    LEARNING_ROUTE, AuthContext, DbSession, authenticate_request, client_ip,
    enforce_read_only_config, ensure_kiosk_data_allowed, rate_limit_ip, require_kiosk_data, require_permission,
    require_rank, session_started_at, station_device,
)
from serversherpa.api.routes.auth import (
    RESET_WINDOW_SECONDS, _scope_out, person_out, session_response, totp_status_out,
)
from serversherpa.api.routes.labels import _scoped_initiative, generated_label_bundle
from serversherpa.api.routes.labels import vocab_usage as _vocab_usage
from serversherpa.api.routes.scans import asset_scan_history
from serversherpa.api.schemas import (
    AssetScanItem, GeneratedLabelBundleOut, HeartbeatIn, HeartbeatOut, KioskAssetDetailOut,
    KioskAssetEndOut, KioskAssetFullOut, KioskAssetMoveOut, KioskAssetRouteOut,
    KioskAssetLookupMatch, KioskAssetLookupOut, KioskAssetOut, KioskAssetsSyncOut,
    KioskLabelContextOut, KioskClientAssetOut, KioskClientAssetsSyncOut, KioskClockInIn,
    KioskClockOutIn, KioskContainerAssetIn, KioskContainerAssetOut,
    KioskContainerAssetRow, KioskContainerOut, KioskContainerRef,
    KioskContainersSyncOut, KioskContainerStateOut, KioskDockPassAssetOut,
    KioskDockPassIn, KioskDockPassOut, KioskEdgeMovePassword,
    KioskEdgeMovePasswordsOut, KioskLabelFontOut, KioskLabelFontsOut,
    KioskLabelTemplateOut, KioskLabelTemplatesSyncOut, KioskLearningBlock,
    KioskLearningLinkIn, KioskLearningLinkOut, KioskLearningOverrideIn, KioskLearningOverrideOut,
    KioskMoveOut,
    KioskPeopleSyncOut, KioskPersonOut, KioskPrinterEventIn,
    KioskRfidEnrollIn, KioskRfidEnrollOut, KioskScanBatchIn, KioskSoundOut,
    KioskScanBatchOut, KioskScanIn, KioskScanRejected, KioskStationScanBatchIn,
    KioskStationHeartbeatIn, KioskStationHeartbeatOut,
    KioskStationScanBatchOut, KioskSetupClearIn, KioskSetupClearOut, KioskSetupIn, KioskSetupOut, KioskSetupReadOut, KioskSetupReaderOut,
    KioskStationClockIn, KioskStationKeyIn, KioskStationKeyOut,
    KioskSignOutIn, KioskTestRenderIn, KioskTestRenderOut, KioskTimeclockEntry, KioskTimeclockLastEntry,
    KioskTimeclockPerson, KioskTimeclockStatusOut, KioskTimeclockTodayEntry,
    KioskTruckContainerIn,
    KioskTruckContainerOut, KioskTruckContainerRow, KioskTruckOut,
    KioskTruckRef, KioskTrucksSyncOut, KioskTruckStateOut, LabelVocabOut,
    MoveLoginIn, PairCreateIn, PairCreateOut,
    PairInfoOut, PairPollIn, PairPollOut, SessionOut, SessionTemplateOut,
    SetupOptionInitiative, SetupOptionScanType, SetupOptionSite, SetupOptionsOut,
    UiPreferences,
)
from serversherpa.api.worker_edits import active_worker_role_condition
from serversherpa.config import get_settings, learning_on
from serversherpa.db.models import (
    Asset, AssetModel, AuditLog, AuthSession, Client, Container, ContainerAsset, Device,
    DockPass, Initiative,
    InitiativeAsset, KioskPairRequest, KioskSound, LabelFont,
    LabelTemplate, LabelVocab, Person, PersonRole,
    RawScan, Site, StatusValue, TimeEntry, Truck, TruckContainer, UserAccount,
    WorkerProfile,
)
from serversherpa.db.ordering import natural, natural_key
from serversherpa.assets.items import asset_statuses
from serversherpa.assets.placement import asset_placements
from serversherpa.labels.fields import FT_PREFIX, design_field_keys
from serversherpa.labels.fonts import resident_object
from serversherpa.labels.label_values import make_model_text
from serversherpa.labels.generate.payloads import (
    asset_payload, container_payload, label_context, load_status_labels, ru_plain,
)
from serversherpa.labels.generate.values import AssetRow, Sites, placeholder_values
from serversherpa.labels.kiosk_templates import (
    design_schema, move_template_set, template_code,
)
# MOCK_VALUES and mock_label_values moved to labels/mock_render.py (the
# portal's test-render shares them); the kiosk names stay importable.
from serversherpa.labels.mock_render import (  # noqa: F401 (re-exported)
    MOCK_VALUES, MockRenderError, label_catalog_keys as _label_catalog_keys,
    mock_label_values, render_mock_label,
)
from serversherpa.labels.template_fonts import design_fonts, fonts_used
from serversherpa.learning import timeclock as learning_timeclock
from serversherpa.learning.models import LearningOverride
from serversherpa.scans.wake import signal_raw_scans
from serversherpa.security import address_blocks
from serversherpa.services import auth as auth_service
from serversherpa.services.asset_lookup import (
    asset_in_reach, asset_moves, find_assets, lookup_reach,
)
from serversherpa.services import biometric
from serversherpa.services import kiosk_config
from serversherpa.services import kiosk_pairing as pairing
from serversherpa.services import move_password as move_password_service
from serversherpa.services import station_keys
from serversherpa.services import timeclock
from serversherpa.services.audit import audit, diff, snapshot
from serversherpa.services.device_online import is_reader_station
from serversherpa.services.fixed_readers import apply_reader_report
from serversherpa.services.kiosk_registration import (  # noqa: F401 (re-exported)
    REGISTRATION_SOON,
    registration_state,
)
from serversherpa.services.password_policy import load_policy
from serversherpa.services.storage import delete_object, get_object, presign_get, put_object
from serversherpa.status.availability import (
    includes_developer_only, is_developer, pickable_asset_statuses, surface_for_sub_type,
)
from serversherpa.status.labels import UNKNOWN_COLOR, status_labels
from serversherpa.wiki.share_links import IpRateLimiter

router = APIRouter(prefix="/kiosk", tags=["kiosk"])
# The Time Clock's Learning routes (learning-link, learning-override):
# app.create_app includes this router, after `router`, only while Learning
# is on, and LEARNING_ROUTE 404s them if it goes off later.
learning_router = APIRouter(prefix="/kiosk", tags=["kiosk"], dependencies=[LEARNING_ROUTE])
logger = logging.getLogger("serversherpa.api.routes.kiosk")


def _err(status: int, code: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, **extra})


def _require_move(actor: AuthContext, initiative_id: uuid.UUID | None) -> None:
    """A move-password session may act only on its own move."""
    locked = actor.session.initiative_id
    if locked is not None and initiative_id != locked:
        raise _err(403, "move_locked")


# ── pairing: kiosk side (no auth) ───────────────────────────────────

@router.post("/pair", response_model=PairCreateOut, status_code=201)
async def create_pair(body: PairCreateIn, request: Request, db: DbSession) -> PairCreateOut:
    try:
        row, token = await pairing.create_request(
            db, serial=body.serial, name=body.name, ip=rate_limit_ip(request))
    except pairing.PairError as exc:
        raise _err(429, exc.code) from None
    return PairCreateOut(code=row.code, poll_token=token,
                         link_url=pairing.link_url(row.code), expires_at=row.expires_at)


@router.post("/pair/{code}/poll", response_model=PairPollOut)
async def poll_pair(
    code: str, body: PairPollIn, request: Request, response: Response, db: DbSession,
) -> PairPollOut:
    row = await pairing.get_by_code(db, code)
    if row is None:
        raise _err(404, "pair_not_found")
    if not pairing.poll_token_matches(body.poll_token, row.poll_token_hash):
        raise _err(403, "pair_forbidden")
    now = datetime.now(UTC)
    status = pairing.effective_status(row, now)
    if status != "approved":
        return PairPollOut(status=status)

    account = await db.scalar(
        select(UserAccount).options(joinedload(UserAccount.person))
        .where(UserAccount.person_id == row.approved_by))
    access = await resolve_access(db, row.approved_by) if account is not None else None
    # A move's hidden kiosk identity can never hand out a session: one minted
    # here would carry no initiative_id, so it would see every move and
    # outlive the password. _decide refuses move sessions; this catches an
    # approval that got stored anyway.
    kiosk_identity = (account is not None
                      and account.person.source == move_password_service.KIOSK_MOVE_SOURCE)
    usable = (account is not None and not kiosk_identity and account.disabled_at is None
              and account.person.archived_at is None
              and access is not None and access.can("kiosk", "view"))
    if not usable:
        denied = await db.execute(
            update(KioskPairRequest)
            .where(KioskPairRequest.id == row.id, KioskPairRequest.status == "approved")
            .values(status="denied", updated_at=now))
        if denied.rowcount == 1:
            audit(db, actor_id=None, entity_type="kiosk_pair", entity_id=row.code,
                  action="kiosk_pair_claim_denied",
                  changes={"serial": row.serial,
                           "approved_by": str(row.approved_by) if row.approved_by else None,
                           **({"reason": "kiosk_identity"} if kiosk_identity else {})},
                  ip=client_ip(request))
            await db.commit()
        else:
            await db.rollback()
        return PairPollOut(status="denied")

    claimed = await db.execute(
        update(KioskPairRequest)
        .where(KioskPairRequest.id == row.id, KioskPairRequest.status == "approved")
        .values(status="claimed", updated_at=now))
    if claimed.rowcount != 1:
        await db.rollback()
        return PairPollOut(status="expired")   # someone else already claimed it

    result = await auth_service.start_session(
        db, account, ip=client_ip(request),
        user_agent=request.headers.get("user-agent"),
        audit_action="login_pair", access=access, client="kiosk", login_method="link")
    return PairPollOut(status="approved", session=session_response(
        result, response, await totp_status_out(db, account), await load_policy(db)))


# ── move password: kiosk side (no auth) ─────────────────────────────

# Per-IP cap on FAILED move-password sign-ins, the /kiosk/pair numbers
# (/auth/login has only its per-account lockout, and a move password has
# no account to lock). Counted from the login_failed audit rows below,
# which all key on entity_id MOVE_LOGIN_AUDIT_ID so the count rides the
# (entity_type, entity_id, at) audit index.
MOVE_LOGIN_IP_LIMIT = pairing.PAIR_IP_LIMIT
MOVE_LOGIN_IP_WINDOW_SECONDS = pairing.PAIR_IP_WINDOW_SECONDS
MOVE_LOGIN_AUDIT_ID = "move-login"
# Across every caller: a botnet spread over many addresses still meets a ceiling.
MOVE_LOGIN_GLOBAL_LIMIT = 300


def _inet_or_none(ip: str) -> str | None:
    """audit_log.ip is INET; rate_limit_ip's shared 'unknown' bucket is not
    an address, so it is stored (and counted) as NULL."""
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return None
    return ip


def move_login_bucket(raw: str) -> str:
    """The rate-limit bucket for a caller: an IPv4 address by itself, an
    IPv6 address by its /64 (an IPv4-mapped one as the IPv4 address; one subscriber holds the whole /64, so
    rotating addresses inside it must not reset the count), anything
    unparseable (the shared 'unknown' bucket) as-is."""
    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        return raw
    if addr.version == 6 and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped        # ::ffff:1.2.3.4 is the IPv4 caller 1.2.3.4
    if addr.version == 6:
        return str(ipaddress.ip_network(f"{addr}/64", strict=False))
    return str(addr)


def _move_login_window():
    since = datetime.now(UTC) - timedelta(seconds=MOVE_LOGIN_IP_WINDOW_SECONDS)
    return (AuditLog.entity_type == "auth", AuditLog.entity_id == MOVE_LOGIN_AUDIT_ID,
            AuditLog.action == "login_failed", AuditLog.at >= since)


async def _move_login_failures(db: AsyncSession, bucket: str) -> int:
    return await db.scalar(
        select(func.count()).select_from(AuditLog).where(
            *_move_login_window(), AuditLog.changes["bucket"].astext == bucket)) or 0


async def _move_login_failures_total(db: AsyncSession) -> int:
    return await db.scalar(
        select(func.count()).select_from(AuditLog).where(*_move_login_window())) or 0


async def move_login_capped(db: AsyncSession, bucket: str) -> bool:
    """True once `bucket` (or every caller together) has reached the
    failure cap. Shared by move-login and biometric sign-in: their failures
    are the same audit rows, so they count against one cap."""
    return (await _move_login_failures(db, bucket) >= MOVE_LOGIN_IP_LIMIT
            or await _move_login_failures_total(db) >= MOVE_LOGIN_GLOBAL_LIMIT)


async def _move_login_failed(db: AsyncSession, ip: str | None, bucket: str, reason: str,
                             status: int = 401, **extra) -> HTTPException:
    audit(db, actor_id=None, entity_type="auth", entity_id=MOVE_LOGIN_AUDIT_ID,
          action="login_failed", changes={"reason": reason, "bucket": bucket, **extra}, ip=ip)
    await db.commit()
    return _err(status, reason)


@router.post("/move-login", response_model=SessionOut)
async def move_login(
    body: MoveLoginIn, request: Request, response: Response, db: DbSession,
) -> SessionOut:
    """Sign a kiosk in with a move's password. The session belongs to the
    move's hidden kiosk identity and is locked to that move (see
    kiosk_setup/setup_options and services/move_password.py)."""
    await address_blocks.raise_if_blocked(db, request)
    raw_ip = rate_limit_ip(request)
    ip = _inet_or_none(raw_ip)
    bucket = move_login_bucket(raw_ip)
    if await move_login_capped(db, bucket):
        raise _err(429, "move_login_rate_limited")
    initiative = await move_password_service.find_initiative_by_password(db, body.password)
    if initiative is None:
        error = await _move_login_failed(db, ip, bucket, "invalid_move_password")
        await address_blocks.record_failure(db, request, address_blocks.MOVE_LOGIN)
        raise error
    if not move_password_service.is_move_active(initiative):
        raise await _move_login_failed(db, ip, bucket, "move_not_active",
                                       initiative_id=str(initiative.id))
    account = await move_password_service.ensure_kiosk_identity(db, initiative)
    access = await resolve_access(db, account.person_id)
    if not access.can("kiosk", "view"):
        # right password, but the identity may not use a kiosk (worker role revoked)
        raise await _move_login_failed(db, ip, bucket, "kiosk_not_allowed", status=403,
                                       initiative_id=str(initiative.id))
    kiosk_move = KioskMoveOut(initiative_id=initiative.id, name=initiative.name)
    result = await auth_service.start_session(
        db, account, ip=client_ip(request), user_agent=request.headers.get("user-agent"),
        audit_action="login_move", access=access, client="kiosk",
        initiative_id=initiative.id, login_method="move")
    return session_response(result, response, await totp_status_out(db, account),
                            await load_policy(db), kiosk_move=kiosk_move)


_EDGE_HASHER = PasswordHasher()


def edge_move_password_version(initiative: Initiative) -> str:
    """Changes whenever the move's (encrypted) password changes."""
    raw = str(initiative.id) + (initiative.kiosk_password_enc or "")
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


@router.get("/edge/move-passwords", response_model=KioskEdgeMovePasswordsOut)
async def edge_move_passwords(
    db: DbSession,
    serial: str = Query(min_length=1, max_length=120),
    have: str | None = Query(None, max_length=64),
    actor: AuthContext = require_kiosk_data(),
) -> KioskEdgeMovePasswordsOut:
    """For the laptop edge: an argon2 hash of the password of the move the
    kiosk with `serial` is set up on, plus the session template for that
    move's kiosk identity, so a move sign-in works offline. Only that move,
    only while active; the plaintext and the HMAC fingerprint key never
    leave the server. Only a registered laptop kiosk the caller is signed in
    on gets it. When `have` matches the move's current `version`, the answer
    is `unchanged` with no hashing and no audit row.
    Spec: docs/superpowers/specs/2026-10-01-kiosk-laptop-design.md"""
    if actor.session.initiative_id is not None:
        raise _err(403, "move_locked")
    device = await db.scalar(select(Device).where(Device.serial == serial))
    if device is None or device.device_type != "kiosk":
        raise _err(404, "device_not_found")
    if device.sub_type != "laptop":
        raise _err(403, "not_a_laptop")
    if registration_state(device.token_expires_at, datetime.now(UTC)) not in ("ok", "soon"):
        raise _err(403, "device_not_registered")
    if device.session_person_id != actor.person.id:
        raise _err(403, "not_signed_in_here")
    initiative = (await db.get(Initiative, device.current_initiative_id)
                  if device.current_initiative_id else None)
    moves: list[KioskEdgeMovePassword] = []
    if (initiative is not None and initiative.kiosk_password_enc
            and move_password_service.is_move(initiative)
            and move_password_service.is_move_active(initiative)):
        version = edge_move_password_version(initiative)
        if have is not None and have == version:
            return KioskEdgeMovePasswordsOut(moves=[], unchanged=True)
        account = await move_password_service.ensure_kiosk_identity(db, initiative)
        access = await resolve_access(db, account.person_id)
        if access.can("kiosk", "view"):
            template = SessionTemplateOut(
                person=person_out(account.person), roles=access.role_names,
                must_change_password=False,
                preferences=UiPreferences.model_validate(account.ui_prefs or {}),
                perms=access.perms, max_rank=access.max_rank, scope=_scope_out(access),
                password_min_length=get_settings().password_min_length,
                totp=await totp_status_out(db, account),
                kiosk_move=KioskMoveOut(initiative_id=initiative.id, name=initiative.name))
            moves.append(KioskEdgeMovePassword(
                initiative_id=initiative.id, name=initiative.name,
                argon2_hash=_EDGE_HASHER.hash(move_password_service.reveal(initiative)),
                session=template, version=version))
            audit(db, actor_id=actor.person.id, entity_type="initiative",
                  entity_id=str(initiative.id), action="kiosk_edge_move_password",
                  changes={"serial": serial})
    await db.commit()
    return KioskEdgeMovePasswordsOut(moves=moves)


# ── pairing: phone side (kiosk:view) ────────────────────────────────

@router.get("/pair/{code}", response_model=PairInfoOut)
async def pair_info(
    code: str, db: DbSession,
    actor: AuthContext = require_permission("kiosk", "view"),
) -> PairInfoOut:
    row = await pairing.get_by_code(db, code)
    if row is None:
        raise _err(404, "pair_not_found")
    return PairInfoOut(code=row.code, kiosk_name=row.kiosk_name, serial=row.serial,
                       status=pairing.effective_status(row, datetime.now(UTC)),
                       expires_at=row.expires_at)


async def _decide(
    db: AsyncSession, code: str, actor: AuthContext, *, new_status: str, action: str,
) -> None:
    # A move-password session must not approve (or deny) a phone pairing:
    # the approval would hand the move's hidden identity to another kiosk
    # without the move lock.
    if actor.session.initiative_id is not None:
        raise _err(403, "move_locked")
    row = await pairing.get_by_code(db, code)
    if row is None:
        raise _err(404, "pair_not_found")
    now = datetime.now(UTC)
    if pairing.effective_status(row, now) != "pending":
        raise _err(409, "pair_not_pending")
    values: dict = {"status": new_status, "updated_at": now}
    if new_status == "approved":
        values["approved_by"] = actor.person.id
    decided = await db.execute(
        update(KioskPairRequest)
        .where(KioskPairRequest.id == row.id, KioskPairRequest.status == "pending")
        .values(**values))
    if decided.rowcount != 1:
        await db.rollback()
        raise _err(409, "pair_not_pending")
    audit(db, actor_id=actor.person.id, entity_type="kiosk_pair",
          entity_id=row.code, action=action,
          changes={"serial": row.serial, "kiosk_name": row.kiosk_name})
    await db.commit()


@router.post("/pair/{code}/approve", status_code=204)
async def approve_pair(
    code: str, db: DbSession,
    actor: AuthContext = require_permission("kiosk", "view"),
) -> None:
    await _decide(db, code, actor, new_status="approved", action="kiosk_pair_approved")


@router.post("/pair/{code}/deny", status_code=204)
async def deny_pair(
    code: str, db: DbSession,
    actor: AuthContext = require_permission("kiosk", "view"),
) -> None:
    await _decide(db, code, actor, new_status="denied", action="kiosk_pair_denied")


# ── heartbeat (kiosk:view) ──────────────────────────────────────────

KIOSK_AUTO_REGISTER_DAYS = 30   # matches the portal's Register default (devices.py::register_device)


def kiosk_sub_type(mode: str, raw_info: dict) -> str:
    """The stored `sub_type` for a pairing kiosk.

    Only `android` is refined: a Zebra handheld running the kiosk app is
    still an Android kiosk, but it is worth telling apart, and the app
    already sends the evidence — `manufacturer`, and `datawedge`, which is
    Zebra's own scanning middleware. Deriving it here rather than offering
    it as a manual choice is deliberate: pairing reassigns `sub_type` on
    every check-in, so a hand-set value would be reverted the next time the
    device connected. `manufacturer` is the primary signal; `datawedge` is a
    fallback in case that string varies across Zebra models."""
    if mode != "android":
        return mode
    manufacturer = str(raw_info.get("manufacturer") or "").lower()
    datawedge = str(raw_info.get("datawedge") or "").lower()
    if "zebra" in manufacturer or datawedge == "true":
        return "zebra"
    return "android"


@router.post("/heartbeat", response_model=HeartbeatOut)
async def heartbeat(
    body: HeartbeatIn, request: Request, db: DbSession,
    actor: AuthContext = require_permission("kiosk", "view"),
) -> HeartbeatOut:
    """Upsert this kiosk's Device row by serial and stamp last_seen_at.
    Creation is audited once (self_register); later beats are telemetry.
    A sign-in beat (body.sign_in) records who is now signed in
    (session_person_id/session_login_method/session_started_at, cleared
    by /kiosk/sign-out) and also auto-registers the kiosk for
    KIOSK_AUTO_REGISTER_DAYS when its registration is none, expired, or
    within REGISTRATION_SOON of expiring; Register/Renew in the portal
    remain available for admins. A pending Clear Setup id is returned as
    `clear_setup` until a beat sends it back as `setup_cleared`, the kiosk
    clears its own setup (POST /kiosk/setup/clear), or the portal cancels
    it."""
    now = datetime.now(UTC)
    # FOR UPDATE: the config merge below reads then bumps config_version, so
    # a concurrent portal edit must wait for this beat (and vice versa).
    device = await db.scalar(select(Device).where(Device.serial == body.serial)
                             .with_for_update())
    if device is None:
        sub_type = kiosk_sub_type(body.mode, body.raw_info)
        device = Device(device_type="kiosk", name=body.name, serial=body.serial,
                        sub_type=sub_type, version=body.version,
                        raw_info=dict(body.raw_info), last_seen_at=now)
        db.add(device)
        await db.flush()
        audit(db, actor_id=actor.person.id, entity_type="device",
              entity_id=str(device.id), action="self_register",
              changes={"serial": body.serial, "name": body.name, "sub_type": sub_type})
    elif device.device_type != "kiosk":
        raise _err(409, "serial_conflict")
    else:
        device.name = body.name
        if body.version is not None:
            device.version = body.version
        # Merge first, then derive from the accumulated raw_info: a beat that
        # omits `manufacturer`/`datawedge` must not demote a known Zebra back
        # to plain `android` when the stored payload still identifies it.
        device.raw_info = {**(device.raw_info or {}), **body.raw_info}
        # A personal device that its owner now checks in as another platform
        # (an Android phone as an iPad, say) loses its assignment and its
        # keys; anyone else's check-in can't change its platform at all. The
        # check-in itself still goes through.
        await biometric.apply_reported_sub_type(
            db, device, kiosk_sub_type(body.mode, device.raw_info),
            actor_id=actor.person.id, ip=client_ip(request))
        device.last_seen_at = now
        device.updated_at = now
    if body.sign_in:
        device.session_person_id = actor.person.id
        device.session_login_method = body.login_method
        device.session_started_at = now
        if registration_state(device.token_expires_at, now) in ("none", "expired", "soon"):
            device.registered_at = now
            device.token_expires_at = now + timedelta(days=KIOSK_AUTO_REGISTER_DAYS)
            audit(db, actor_id=actor.person.id, entity_type="device",
                  entity_id=str(device.id), action="register",
                  changes={"days": KIOSK_AUTO_REGISTER_DAYS,
                           "token_expires_at": device.token_expires_at.isoformat(),
                           "source": "kiosk_sign_in"})
    # Clear Setup: an acknowledgment of exactly the pending id closes it. A
    # stale id (re-requested since) or one after a cancel is ignored. The
    # close is a guarded UPDATE so an admin's re-request that lands after
    # this row was read can never be wiped by the old acknowledgment.
    if body.setup_cleared is not None and device.setup_clear_id == body.setup_cleared:
        requested_by = device.setup_clear_requested_by
        closed = await db.execute(
            update(Device)
            .where(Device.id == device.id, Device.setup_clear_id == body.setup_cleared)
            .values(setup_clear_id=None, setup_clear_requested_at=None,
                    setup_clear_requested_by=None)
            .execution_options(synchronize_session=False))
        # Reload what the database now holds, so the reply (and the ORM's
        # later flush) reflect the real state, never the stale read.
        await db.refresh(device, ["setup_clear_id", "setup_clear_requested_at",
                                  "setup_clear_requested_by"])
        if closed.rowcount:
            audit(db, actor_id=actor.person.id, entity_type="device",
                  entity_id=str(device.id), action="setup_cleared",
                  changes={"request_id": str(body.setup_cleared),
                           "requested_by": str(requested_by) if requested_by else None})
    # body.reader is accepted and ignored: reader telemetry arrives only on
    # POST /kiosk/station/heartbeat, under the station key.
    # Config and scan-type sync serve only the kiosk this sign-in session
    # belongs to: a kiosk session (move-password ones included) is bound to
    # the serial of its first beat, and never syncs for any other serial,
    # sign-in or not. Portal sessions never sync. A station-keyed RFID or Dock
    # Station syncs config only on /kiosk/station/heartbeat (scan type still comes
    # back to its own session).
    own_kiosk = await _bind_kiosk_session(db, actor, device)
    # Reader telemetry (and so config) rides the station heartbeat only for
    # an RFID or Dock Station; a keyed Label Station has no station heartbeat.
    if own_kiosk and (device.station_key_hash is None or not is_reader_station(device)):
        sync = await _sync_config(db, device, body.config, body.config_changed_at,
                                  body.config_applied_version, now=now,
                                  actor_id=actor.person.id)
    else:
        sync = {"server_time": now, "config_version": device.config_version or 0,
                "config": None, **(await _scan_fields(db, device) if own_kiosk
                                   else {"scan_status": None, "scan_status_label": None})}
    await db.commit()
    return HeartbeatOut(device_id=device.id, name=device.name,
                        registration=registration_state(device.token_expires_at, now),
                        token_expires_at=device.token_expires_at,
                        clear_setup=device.setup_clear_id,
                        client_ip=client_ip(request), **sync)


async def _bind_kiosk_session(db: AsyncSession, actor: AuthContext, device: Device) -> bool:
    """True when the caller's session is a kiosk session that belongs to
    `device`'s serial. An unbound kiosk session is bound to it here, in the
    caller's transaction, by a guarded UPDATE: under concurrency the first
    binding wins and the loser reads it back.

    The binding of a password session is that person's password sign-in on
    this device, so it renews their biometric key here (its 30 days count
    from the sign-in). Only the session row's own login_method counts,
    never the heartbeat's self-reported one; NULL (an old row) is not a
    password sign-in."""
    session = actor.session
    if session.client != "kiosk":
        return False
    if session.kiosk_serial is None:
        bound = await db.execute(
            update(AuthSession)
            .where(AuthSession.id == session.id, AuthSession.kiosk_serial.is_(None))
            .values(kiosk_serial=device.serial)
            .execution_options(synchronize_session=False))
        await db.refresh(session, ["kiosk_serial"])
        if bound.rowcount == 1 and session.login_method == "password":
            await biometric.renew_on_password_bind(
                db, session.person_id, device.id, at=session_started_at(session))
    return session.kiosk_serial == device.serial


async def own_device(db: AsyncSession, actor: AuthContext, *, lock: bool = False) -> Device:
    """The caller's own phone: the kiosk Device whose serial the caller's
    kiosk session is bound to (by its first heartbeat, _bind_kiosk_session,
    or by a biometric sign-in). The device is never taken from the request,
    so a session reaches only the phone it is bound to. A portal session, an
    unbound kiosk session, or a serial with no kiosk row is 403
    `not_this_kiosk`. `lock` reads the row FOR UPDATE."""
    session = actor.session
    if session.client != "kiosk" or session.kiosk_serial is None:
        raise _err(403, "not_this_kiosk")
    stmt = select(Device).where(Device.serial == session.kiosk_serial,
                                Device.device_type == "kiosk")
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    device = await db.scalar(stmt)
    if device is None:
        raise _err(403, "not_this_kiosk")
    return device


async def _scan_fields(db: AsyncSession, device: Device) -> dict:
    label = None
    if device.scan_status:
        scan_type = await db.get(StatusValue, ("asset", device.scan_status))
        label = scan_type.label if scan_type else None
    return {"scan_status": device.scan_status, "scan_status_label": label}


async def _sync_config(db: AsyncSession, device: Device, config: dict | None,
                       changed_at: datetime | None, applied_version: int | None,
                       *, now: datetime, actor_id: uuid.UUID | None) -> dict:
    """Kiosk settings sync on a check-in (the device row is already locked
    FOR UPDATE). A report is merged by kiosk_config's newest-wins rule; the
    applied version is recorded whenever the beat sends it. Returns the
    reply's server_time / config_version / config / scan type fields.

    A kiosk claiming a version the portal never issued (above
    config_version: its row was recreated by Clear Offline, a delete or a
    database revert) is treated as behind, so it is sent the document, and
    its applied version is recorded as null, so the page shows pending (a
    clamp would read as in sync). The kiosk takes a reply version below the
    one it sent as a reset and applies it."""
    if config is not None:
        await kiosk_config.accept_kiosk_report(db, device, config, changed_at, now=now,
                                               actor_id=actor_id)
    version = device.config_version or 0
    effective = applied_version
    if applied_version is not None:
        if applied_version > version:
            device.config_applied_version = None
            effective = None
        else:
            device.config_applied_version = applied_version
    return {"server_time": now, **kiosk_config.reply_fields(device, effective),
            **(await _scan_fields(db, device))}


@router.post("/sign-out", status_code=204)
async def sign_out(
    body: KioskSignOutIn, db: DbSession,
    actor: AuthContext = require_permission("kiosk", "view"),
) -> None:
    """Clear this kiosk's signed-in session, if it's still this person's.
    Always 204 — a missing device or someone else's session is not an
    error, since the kiosk is about to drop its own token either way."""
    device = await db.scalar(select(Device).where(Device.serial == body.serial))
    if device is None:
        return
    if device.session_person_id is not None and device.session_person_id != actor.person.id:
        return
    device.session_person_id = None
    device.session_login_method = None
    device.session_started_at = None
    device.updated_at = datetime.now(UTC)
    await db.commit()


# ── setup wizard (kiosk:view) ────────────────────────────────────────

# Terminal/historical keys from the initiative status vocabulary seeded in
# migrations/versions/0016_initiatives.py (record_type="initiative"):
# planned / scheduled / in_progress / on_hold are active work; completed
# and cancelled are done and excluded from the kiosk's move list.
HISTORICAL_INITIATIVE_STATUSES = ("completed", "cancelled")


async def _initiative_status_labels(db: AsyncSession) -> dict[str, str]:
    rows = await db.execute(
        select(StatusValue.key, StatusValue.label)
        .where(StatusValue.record_type == "initiative"))
    return dict(rows.all())


async def _allowed_initiatives_with_sites(
    db: AsyncSession,
) -> list[tuple[Initiative, Site | None, Site | None, Client | None]]:
    """Move initiatives that are not complete or historical, each paired
    with its origin (source) and destination Site rows and its Client, all
    via outer joins — any of these can be absent (a move that hasn't had
    its sites or client set yet). Ordered with in-progress moves first,
    then everything else, then by the earliest scheduled_start (nulls
    last), then by name."""
    Origin = aliased(Site)
    Dest = aliased(Site)
    in_progress_first = case((Initiative.status == "in_progress", 0), else_=1)
    return list((await db.execute(
        select(Initiative, Origin, Dest, Client)
        .outerjoin(Origin, Initiative.origin_site_id == Origin.id)
        .outerjoin(Dest, Initiative.destination_site_id == Dest.id)
        .outerjoin(Client, Initiative.client_id == Client.id)
        .where(Initiative.initiative_type == "move",
               Initiative.archived_at.is_(None),
               Initiative.status.not_in(HISTORICAL_INITIATIVE_STATUSES))
        .order_by(in_progress_first, Initiative.scheduled_start.is_(None),
                  Initiative.scheduled_start, natural(Initiative.name)))).all())


# A Label Station records one scan type only (Jimmy, 2026-10-19).
LABEL_STATION_SCAN_STATUS = "labeled"


def is_station(device: Device) -> bool:
    """A kiosk set up as an RFID, Label, Time Clock or Dock Station; each holds a
    station key (deps.station_device scopes the routes by type). RFID, Label and
    Dock Stations are laptops; a Time Clock Station may also be an Android,
    Zebra or iOS kiosk (station_keys.station_sub_type_ok)."""
    return (station_keys.station_sub_type_ok(device)
            and device.station_type in station_keys.STATION_TYPES)


# The browser kiosk (device sub type "web") has no reader and no Active scan
# type; kiosk/src/lib/scanTypePicker.ts webScanTypes applies the same rule.
WEB_KIOSK_HIDDEN_SCAN_STATUS = "active"


async def allowed_scan_types(
        db: AsyncSession, device: Device, developer: bool) -> list[StatusValue]:
    """The scan types this kiosk may be set to, by Kiosk Setup's rule: the
    asset status values its surface offers (kiosk web for a web, laptop or pi
    kiosk; kiosk app for an android, zebra or ios one; both for a kiosk of
    unknown kind), with developer-only ones only when `developer`. On an RFID
    or Dock Station only those whose label contains "RFID" (any case); a Label
    Station only Labeled. A "web" (browser) kiosk never gets an RFID label or
    Active. None without a current move."""
    if device.current_initiative_id is None:
        return []
    types = await pickable_asset_statuses(
        db, surface_for_sub_type(device.sub_type), developer)
    if device.station_type == "label":
        return [t for t in types if t.key == LABEL_STATION_SCAN_STATUS]
    if is_reader_station(device):
        types = [t for t in types if "rfid" in t.label.lower()]
    if device.sub_type == "web":
        types = [t for t in types if "rfid" not in t.label.lower()
                 and t.key != WEB_KIOSK_HIDDEN_SCAN_STATUS]
    return types


@router.get("/setup-options", response_model=SetupOptionsOut)
async def setup_options(
    db: DbSession,
    surface: Annotated[str | None, Query()] = None,
    actor: AuthContext = require_kiosk_data(),
) -> SetupOptionsOut:
    """Move initiatives that are not complete or historical (see
    HISTORICAL_INITIATIVE_STATUSES) and the asset status values the kiosk
    surface offers (`surface` kiosk_web or kiosk_app; without it only those
    both offer; anything else is 422 `unknown_surface`), for the
    Kiosk Setup wizard's card pickers. Workers hold kiosk:view but not
    initiatives:view, so they cannot call /initiatives directly; this
    endpoint gives the kiosk only the narrow slice of that data the wizard
    needs, including the status label and client name for display.

    The *filter* matches the portal's move picker in spirit (not-complete,
    not-cancelled moves — see the docstring above); the *scope* is
    deliberately wider than the portal's equivalent. This runs with no
    scope_conditions applied at all: it is gated on kiosk:view only, so any
    signed-in kiosk user sees every active move and its sites, regardless
    of client/initiative anchoring. Applying the portal's scope here would
    leave client/vendor kiosk users staring at an empty list (they hold no
    initiatives:view-shaped scope), and workers are self-anchored rather
    than initiative-anchored, so there is no narrower scope to apply that
    would still let a worker set up a kiosk. See the spec's security notes
    for the accepted-risk writeup. One exception: a person with client group
    limits gets 403 `forbidden` here and on every kiosk route that hands
    out roster or asset data (`require_kiosk_data`), because none of them
    apply group rules. `developer_only_included` is true when a returned scan
    type is there only because the caller is a developer (always false without
    `surface`, which is answered as for a non-developer)."""
    if surface is not None and surface not in ("kiosk_web", "kiosk_app"):
        raise _err(422, "unknown_surface")
    rows = await _allowed_initiatives_with_sites(db)
    if actor.session.initiative_id is not None:
        # a move-password session sees only its own move (none once that
        # move has gone inactive — the filters above still apply)
        rows = [r for r in rows if r[0].id == actor.session.initiative_id]
    # Without `surface` answer as a non-developer: edge builds from before this change
    # call without it and cache every 200 in a cache shared by all users of a laptop.
    developer = surface is not None and is_developer(actor)
    scan_types = await pickable_asset_statuses(db, surface, developer)
    status_labels = await _initiative_status_labels(db)
    # every active site, for a Time Clock station's no-move Site step; a
    # move-password session can only set up its own move, so it gets none
    sites = [] if actor.session.initiative_id is not None else list((await db.scalars(
        select(Site).where(Site.archived_at.is_(None))
        .order_by(natural(Site.name)))).all())
    return SetupOptionsOut(
        initiatives=[
            SetupOptionInitiative(
                id=i.id, name=i.name, status=i.status,
                status_label=status_labels.get(i.status, i.status),
                client_name=client.name if client else None,
                scheduled_start=(i.scheduled_start.isoformat()
                                if i.scheduled_start else None),
                scheduled_end=i.scheduled_end.isoformat() if i.scheduled_end else None,
                source_site=SetupOptionSite(id=origin.id, name=origin.name) if origin else None,
                destination_site=(SetupOptionSite(id=dest.id, name=dest.name)
                                  if dest else None))
            for i, origin, dest, client in rows],
        scan_types=[SetupOptionScanType(key=s.key, label=s.label, color=s.color)
                   for s in scan_types],
        sites=[SetupOptionSite(id=s.id, name=s.name) for s in sites],
        developer_only_included=includes_developer_only(scan_types, surface))


@router.post("/setup", response_model=KioskSetupOut)
async def kiosk_setup(
    body: KioskSetupIn, db: DbSession,
    actor: AuthContext = require_kiosk_data(),
) -> KioskSetupOut:
    """Stamps this kiosk's Device row (found by serial) with the move, the
    move's source or destination site, and the scan type chosen in the
    Kiosk Setup wizard. A Time Clock station takes no scan type, and its
    move is optional: with no move the site is any active site (role
    "other") or none. Not read-only exempt — this is a write. A
    move-password session may set up only its own move (never no move)."""
    _require_move(actor, body.initiative_id)
    device = await db.scalar(select(Device).where(Device.serial == body.serial))
    if device is None or device.device_type != "kiosk":
        raise _err(404, "device_not_found")
    timeclock_station = body.station_type == station_keys.TIMECLOCK
    initiative = None
    if body.initiative_id is not None or not timeclock_station:
        initiative = (await db.get(Initiative, body.initiative_id)
                      if body.initiative_id is not None else None)
        if (initiative is None or initiative.initiative_type != "move"
                or initiative.status in HISTORICAL_INITIATIVE_STATUSES
                or initiative.archived_at is not None):
            raise _err(422, "bad_initiative")
    scan_type = None
    if not timeclock_station:
        # A Label Station records Labeled whatever the client sent.
        scan_key = (LABEL_STATION_SCAN_STATUS if body.station_type == "label"
                    else body.scan_status)
        scan_type = (await db.get(StatusValue, ("asset", scan_key))
                     if scan_key is not None else None)
        # An inactive status is only left out of the scan type pickers;
        # a kiosk that names one is still set up with it (Jimmy, 2026-11-27).
        if scan_type is None:
            raise _err(422, "bad_scan_status")
    site = None
    site_role = None
    if initiative is not None:
        # a move's kiosk stands at its source or destination (a missing
        # site never matches a move whose site is unset)
        if body.site_id is not None and body.site_id == initiative.origin_site_id:
            site_role = "source"
        elif body.site_id is not None and body.site_id == initiative.destination_site_id:
            site_role = "destination"
        else:
            raise _err(422, "bad_site")
        site = await db.get(Site, body.site_id)
        if site is None:
            raise _err(422, "bad_site")
    elif body.site_id is not None:
        # a Time Clock station with no move: any active site
        site = await db.get(Site, body.site_id)
        if site is None or site.archived_at is not None:
            raise _err(422, "bad_site")
        site_role = "other"
    if body.station_type in station_keys.READER_STATION_TYPES:
        if body.reader is None:
            raise _err(422, "reader_required")
        if device.sub_type != "laptop":
            raise _err(422, "rfid_needs_laptop")

    now = datetime.now(UTC)
    station_changes: dict[str, dict] = {}

    def _stamp(field: str, new) -> None:
        old = getattr(device, field)
        old_cmp = old if old is None or isinstance(old, dict) else str(old)
        if old_cmp != new:
            station_changes[field] = {"from": old_cmp, "to": new}
            setattr(device, field, new)

    # a station key covers one station type and one move (or no move, on a
    # Time Clock station): changing either revokes it, including a move
    # going from none to one or back (re-setup with the same type and move
    # keeps it)
    new_initiative_id = initiative.id if initiative is not None else None
    if device.station_key_hash is not None:
        if device.station_type != body.station_type:
            await station_keys.revoke(db, device, actor_id=actor.person.id,
                                      reason="station_type_change")
        elif device.current_initiative_id != new_initiative_id:
            await station_keys.revoke(db, device, actor_id=actor.person.id,
                                      reason="move_change")

    if body.station_type in station_keys.READER_STATION_TYPES:
        reader = body.reader
        _stamp("station_type", body.station_type)
        _stamp("rfid_reader_ip", str(reader.ip))
        _stamp("rfid_reader_serial", reader.serial)
        _stamp("rfid_reader_model", reader.model)
        _stamp("rfid_reader_versions", dict(reader.versions))
        device.rfid_paired_at = now
    elif body.station_type in ("label", station_keys.TIMECLOCK):
        _stamp("station_type", body.station_type)
        for field in ("rfid_reader_ip", "rfid_reader_serial",
                      "rfid_reader_model", "rfid_reader_versions"):
            _stamp(field, None)
        device.rfid_paired_at = None
        # a Label or Time Clock Station keeps its station key unless the
        # type or move changed (revoked above)
    elif device.station_type is not None:
        # set up again as a regular kiosk: no longer a Label, RFID, Time
        # Clock or Dock Station, and no paired reader (its key was revoked above as
        # a type change), so it can be someone's personal phone again
        _stamp("station_type", None)
        for field in ("rfid_reader_ip", "rfid_reader_serial",
                      "rfid_reader_model", "rfid_reader_versions"):
            _stamp(field, None)
        device.rfid_paired_at = None

    device.current_initiative_id = new_initiative_id
    device.site_id = site.id if site is not None else None
    device.scan_status = scan_type.key if scan_type is not None else None
    device.updated_at = datetime.now(UTC)
    audit(db, actor_id=actor.person.id, entity_type="device",
          entity_id=str(device.id), action="kiosk_setup",
          changes={"initiative_id": str(new_initiative_id) if new_initiative_id else None,
                   "site_id": str(site.id) if site is not None else None,
                   "scan_status": device.scan_status})
    if station_changes:
        audit(db, actor_id=actor.person.id, entity_type="device",
              entity_id=str(device.id), action="kiosk_station_setup",
              changes=station_changes)
    await db.commit()
    return KioskSetupOut(
        device_id=device.id, initiative_id=new_initiative_id,
        initiative_name=initiative.name if initiative is not None else None,
        site_id=device.site_id, site_name=site.name if site is not None else None,
        site_role=site_role, scan_status=device.scan_status,
        scan_status_label=scan_type.label if scan_type is not None else None)


# What POST /kiosk/setup/clear sets to None: the setup and any station mark
# with its paired reader.
_SETUP_CLEAR_FIELDS = ("station_type", "rfid_reader_ip", "rfid_reader_serial",
                       "rfid_reader_model", "rfid_reader_versions", "rfid_paired_at",
                       "current_initiative_id", "site_id", "scan_status")


@router.post("/setup/clear", response_model=KioskSetupClearOut)
async def kiosk_setup_clear(
    body: KioskSetupClearIn, db: DbSession,
    actor: AuthContext = require_kiosk_data(),
) -> KioskSetupClearOut:
    """Takes this kiosk (found by serial) back to not set up: its move, site
    and scan type, any station mark (Label, RFID, Time Clock or Dock) with
    the paired reader, and the station key. A pending portal Clear Setup is
    closed too. Leaves the personal assignment, the config and the
    fingerprint keys alone. A kiosk already clear, with no Clear Setup
    pending, answers 200 and writes nothing, before the move check, so a
    retry after a lost answer ends in 200 for a move-password session too.
    Not read-only exempt — this is a write. Otherwise a move-password
    session may clear only a kiosk on its own move. The row is read FOR
    UPDATE, so a portal Clear Setup or a re-setup committed meanwhile is
    seen, never overwritten from a stale read."""
    device = await db.scalar(select(Device).where(Device.serial == body.serial)
                             .with_for_update())
    if device is None or device.device_type != "kiosk":
        raise _err(404, "device_not_found")
    if (device.station_key_hash is None and device.setup_clear_id is None
            and all(getattr(device, f) is None for f in _SETUP_CLEAR_FIELDS)):
        return KioskSetupClearOut(device_id=device.id)
    _require_move(actor, device.current_initiative_id)
    await station_keys.revoke(db, device, actor_id=actor.person.id,
                              reason="setup_cleared")
    changes: dict[str, dict] = {}
    for field in _SETUP_CLEAR_FIELDS:
        old = getattr(device, field)
        if old is None:
            continue
        changes[field] = {"from": old if isinstance(old, dict) else str(old), "to": None}
        setattr(device, field, None)
    if device.setup_clear_id is not None:
        audit(db, actor_id=actor.person.id, entity_type="device",
              entity_id=str(device.id), action="setup_cleared",
              changes={"request_id": str(device.setup_clear_id),
                       "requested_by": (str(device.setup_clear_requested_by)
                                        if device.setup_clear_requested_by else None),
                       "source": "kiosk"})
        device.setup_clear_id = None
        device.setup_clear_requested_at = None
        device.setup_clear_requested_by = None
    if changes:
        device.updated_at = datetime.now(UTC)
        audit(db, actor_id=actor.person.id, entity_type="device",
              entity_id=str(device.id), action="kiosk_setup_cleared",
              changes=changes)
    await db.commit()
    return KioskSetupClearOut(device_id=device.id)


@router.post("/station-key", response_model=KioskStationKeyOut)
async def issue_station_key(
    body: KioskStationKeyIn, db: DbSession,
    actor: AuthContext = require_kiosk_data(),
) -> KioskStationKeyOut:
    """Issue (or replace) this RFID, Label, Time Clock or Dock Station's key. The raw key is
    returned once; only its sha256 is stored. A move-password session may
    issue only for the move the kiosk is set up for (never for a Time Clock
    Station set up with no move)."""
    device = await db.scalar(select(Device).where(Device.serial == body.serial))
    if device is None or device.device_type != "kiosk":
        raise _err(404, "device_not_found")
    # the code stays not_rfid_station for old edges, though a Label, Time
    # Clock or Dock Station now qualifies too; only a Time Clock Station
    # may hold a key with no move
    if not is_station(device) or (device.current_initiative_id is None
                                  and device.station_type != station_keys.TIMECLOCK):
        raise _err(409, "not_rfid_station")
    if registration_state(device.token_expires_at, datetime.now(UTC)) not in ("ok", "soon"):
        raise _err(409, "kiosk_not_registered")
    if device.setup_clear_id is not None:
        raise _err(409, "setup_clear_pending")
    if device.session_person_id != actor.person.id:
        raise _err(403, "not_signed_in_here")
    _require_move(actor, device.current_initiative_id)
    if actor.session.initiative_id is not None:
        via = "move_password"
    else:
        via = device.session_login_method or "password"
    key = await station_keys.issue(db, device, actor_id=actor.person.id, via=via)
    await db.commit()
    return KioskStationKeyOut(key=key)


@router.get("/setup", response_model=KioskSetupReadOut)
async def kiosk_setup_read(
    db: DbSession,
    serial: str = Query(min_length=1, max_length=120),
    actor: AuthContext = require_kiosk_data(),
) -> KioskSetupReadOut:
    """Read-back of what the portal holds for this kiosk's setup: move,
    site, scan type, station type and paired reader. A move-password
    session sees only a kiosk set up for its own move (404 otherwise, so
    other kiosks' serials are not revealed)."""
    device = await db.scalar(select(Device).where(
        Device.serial == serial, Device.device_type == "kiosk"))
    if device is None:
        raise _err(404, "device_not_found")
    locked_to = actor.session.initiative_id
    if locked_to is not None and device.current_initiative_id != locked_to:
        raise _err(404, "device_not_found")
    initiative = (await db.get(Initiative, device.current_initiative_id)
                  if device.current_initiative_id else None)
    site = await db.get(Site, device.site_id) if device.site_id else None
    scan_type = (await db.get(StatusValue, ("asset", device.scan_status))
                 if device.scan_status else None)
    reader = None
    if device.rfid_reader_serial:
        reader = KioskSetupReaderOut(
            ip=str(device.rfid_reader_ip) if device.rfid_reader_ip else None,
            serial=device.rfid_reader_serial, model=device.rfid_reader_model)
    return KioskSetupReadOut(
        device_id=device.id,
        initiative_id=device.current_initiative_id,
        initiative_name=initiative.name if initiative else None,
        site_id=device.site_id, site_name=site.name if site else None,
        scan_status=device.scan_status,
        scan_status_label=scan_type.label if scan_type else None,
        station_type=device.station_type, reader=reader)


# ── local-data sync (kiosk:view) ─────────────────────────────────────


@router.get("/sync/assets", response_model=KioskAssetsSyncOut)
async def sync_assets(
    db: DbSession,
    initiative_id: uuid.UUID = Query(...),
    actor: AuthContext = require_kiosk_data(),
) -> KioskAssetsSyncOut:
    """Every asset on this move's roster, for the kiosk's local
    (IndexedDB) copy of the move: identity fields (asset ID, name, RFID,
    serial, make/model) plus `label` — the full label placeholder map
    for that asset on this move, computed by the label generator's own
    `placeholder_values` so an offline kiosk renders the same values a
    generated label carries. Of the uploaded From-To row (`raw_ft`) only
    the columns the move's active templates place come down.

    One response, no paging: the whole roster comes down in a single
    fetch (the portal's convention for roster-shaped data — see
    /initiatives/{id}/assets). A roster is hundreds to a few thousand
    rows; at roughly 400-600 bytes per row that is well under a
    megabyte, and the kiosk fetches it once per setup.

    404 `initiative_not_found` for an unknown id; 422 `bad_initiative`
    when the initiative is not a move. Gated on kiosk:view only, like
    the rest of this router (see /kiosk/setup-options' scope note); a
    move-password session may sync only its own move (403 `move_locked`)."""
    _require_move(actor, initiative_id)
    return await _assets_body(db, initiative_id)


async def _assets_body(db: AsyncSession, initiative_id: uuid.UUID) -> KioskAssetsSyncOut:
    initiative = await db.get(Initiative, initiative_id)
    if initiative is None:
        raise _err(404, "initiative_not_found")
    if initiative.initiative_type != "move":
        raise _err(422, "bad_initiative")

    origin = (await db.get(Site, initiative.origin_site_id)
              if initiative.origin_site_id else None)
    destination = (await db.get(Site, initiative.destination_site_id)
                   if initiative.destination_site_id else None)
    sites = Sites(origin=origin, destination=destination)
    catalog_keys = await _label_catalog_keys(db)
    asset_statuses = await load_status_labels(db, "asset")
    ft_headers = await _placed_ft_headers(db, initiative)

    # Which crate holds each asset — one row per asset by the unique
    # constraint on `container_assets.asset_id`. The Trucks screen resolves
    # a scanned asset to its container locally, so this rides along here
    # rather than costing a round trip per scan.
    packed_in = dict((await db.execute(
        select(ContainerAsset.asset_id, ContainerAsset.container_id)
        .join(InitiativeAsset, InitiativeAsset.asset_id == ContainerAsset.asset_id)
        .where(InitiativeAsset.initiative_id == initiative.id))).all())

    rows = (await db.execute(
        select(Asset, InitiativeAsset, AssetModel)
        .join(InitiativeAsset, InitiativeAsset.asset_id == Asset.id)
        .outerjoin(AssetModel, AssetModel.id == Asset.model_id)
        .where(InitiativeAsset.initiative_id == initiative.id)
        .order_by(Asset.legacy_id))).all()

    assets: list[KioskAssetOut] = []
    for asset, ia, model in rows:
        # Everything but `label` comes from asset_payload, the same dict the
        # portal hands labels.fields.field_values, so the two can't drift.
        item = asset_payload(asset, ia, model, asset_statuses,
                             container_id=packed_in.get(asset.id))
        item["raw_ft"] = _placed_ft(item["raw_ft"], ft_headers)
        asset_row = AssetRow(
            asset_id=asset.id, legacy_id=asset.legacy_id, name=asset.name,
            serial_number=asset.serial_number,
            make=item["make"], model=item["model"],
            source_rack=ia.source_rack, source_ru=ia.source_ru,
            source_position=ia.source_position, destination_rack=ia.destination_rack,
            destination_ru=ia.destination_ru,
            destination_position=ia.destination_position)
        label = placeholder_values(asset_row, initiative, sites, catalog_keys)
        assets.append(KioskAssetOut(**item, label=label))

    return KioskAssetsSyncOut(
        initiative_id=initiative.id, initiative_name=initiative.name,
        generated_at=datetime.now(UTC), assets=assets,
        # the same move values the portal generator prints from
        label_context=KioskLabelContextOut(
            **label_context(initiative, origin, destination), catalog_keys=catalog_keys))


async def _placed_ft_headers(db: AsyncSession, initiative: Initiative) -> set[str]:
    """The From-To headers the move's template set places (`ft:<header>`
    field keys of its schema 2 designs): the only uploaded columns an asset
    sync sends."""
    return {key[len(FT_PREFIX):] for picked in await move_template_set(db, initiative)
            for key in design_field_keys(picked.template.design) if key.startswith(FT_PREFIX)}


def _placed_ft(raw_ft: dict | None, headers: set[str]) -> dict | None:
    """An asset's From-To row cut down to `headers`; None when nothing is left."""
    if not raw_ft or not headers:
        return None
    return {h: v for h, v in raw_ft.items() if h in headers} or None


@router.get("/sync/people", response_model=KioskPeopleSyncOut)
async def sync_people(
    db: DbSession,
    actor: AuthContext = require_permission("kiosk", "view"),
) -> KioskPeopleSyncOut:
    """Every non-archived person who has a worker profile, an active
    worker role or a user account, for the kiosk's local copy of the
    people list — the set a kiosk needs to recognize whoever walks up to it.

    Privacy note: this caches names and RFID tags on the kiosk itself
    (IndexedDB, so they survive a reload). That is internal directory
    data, not contact details — no email, phone, or address is sent —
    and the endpoint is gated on kiosk:view, the same gate as the rest
    of this router. Contacts with no worker profile, worker role or
    account (client-side people) are never included. One response, no
    paging: the list is a few hundred rows at most."""
    return await _people_body(db)


async def _people_body(db: AsyncSession) -> KioskPeopleSyncOut:
    # an exists(), not a join: a person with several grants is listed once
    worker_role = exists().where(PersonRole.person_id == Person.id,
                                 active_worker_role_condition())
    rows = (await db.execute(
        select(Person,
               WorkerProfile.person_id.isnot(None) | worker_role,
               UserAccount.person_id.isnot(None))
        .outerjoin(WorkerProfile, WorkerProfile.person_id == Person.id)
        .outerjoin(UserAccount, UserAccount.person_id == Person.id)
        .where(Person.archived_at.is_(None),
               Person.source != move_password_service.KIOSK_MOVE_SOURCE,
               (WorkerProfile.person_id.isnot(None))
               | (UserAccount.person_id.isnot(None)) | worker_role)
        .order_by(natural(Person.last_name), natural(Person.first_name)))).all()
    return KioskPeopleSyncOut(
        generated_at=datetime.now(UTC),
        people=[KioskPersonOut(id=p.id, display_name=p.display_name,
                               first_name=p.first_name, last_name=p.last_name,
                               preferred_name=p.preferred_name,
                               rfid_tag=p.rfid_tag, badge_uid=p.badge_uid,
                               job_title=p.job_title, external_id=p.external_id,
                               is_worker=is_worker, has_account=has_account)
                for p, is_worker, has_account in rows])


@router.get("/sync/containers", response_model=KioskContainersSyncOut)
async def sync_containers(
    db: DbSession,
    initiative_id: uuid.UUID = Query(...),
    actor: AuthContext = require_kiosk_data(),
) -> KioskContainersSyncOut:
    """Every unarchived container on this move, for the kiosk's local
    copy — what the Containers screen matches a scanned crate against
    (RFID tag, label tag, or name) and what its header card shows
    (type, status, site) without a round trip.

    Containers belong to a move via `containers.initiative_id` (migration
    0057), so this is scoped exactly the way /sync/assets is: one move,
    one response, no paging — a move's container list is tens to a few
    hundred rows. Archived containers are left out; a kiosk should not be
    able to pack into something the portal has retired.

    `asset_count` is the count at sync time, for the card's opening
    number; the screen keeps its own live count from there, and every
    pack/unpack answer carries the server's fresh count anyway.

    404 `initiative_not_found` for an unknown id; 422 `bad_initiative`
    when the initiative is not a move — same contract as /sync/assets
    (including 403 `move_locked` for another move under a move password).
    Gated on kiosk:view, like the rest of this router."""
    _require_move(actor, initiative_id)
    return await _containers_body(db, initiative_id)


async def _containers_body(db: AsyncSession, initiative_id: uuid.UUID) -> KioskContainersSyncOut:
    initiative = await db.get(Initiative, initiative_id)
    if initiative is None:
        raise _err(404, "initiative_not_found")
    if initiative.initiative_type != "move":
        raise _err(422, "bad_initiative")

    rows = (await db.execute(
        select(Container, Site.name)
        .outerjoin(Site, Site.id == Container.site_id)
        .where(Container.initiative_id == initiative.id,
               Container.archived_at.is_(None))
        .order_by(natural(Container.name)))).all()

    ids = [c.id for c, _ in rows]
    counts = dict((await db.execute(
        select(ContainerAsset.container_id, func.count())
        .where(ContainerAsset.container_id.in_(ids))
        .group_by(ContainerAsset.container_id))).all()) if ids else {}
    statuses = await load_status_labels(db, "container")
    types = await load_status_labels(db, "container_type")

    return KioskContainersSyncOut(
        initiative_id=initiative.id, generated_at=datetime.now(UTC),
        containers=[KioskContainerOut(**container_payload(
            c, status_labels=statuses, type_labels=types, site_name=site_name,
            asset_count=counts.get(c.id, 0))) for c, site_name in rows])


@router.get("/sync/label-templates", response_model=KioskLabelTemplatesSyncOut)
async def sync_label_templates(
    db: DbSession,
    initiative_id: uuid.UUID = Query(...),
    actor: AuthContext = require_kiosk_data(),
) -> KioskLabelTemplatesSyncOut:
    """The move's label template set, for a Label Printing kiosk to print
    offline: every active Front, Container and Container Info template,
    every template linked to the move's origin or destination site, every
    "generic"-named template, and "Generic Rack and RU" as the fallback
    when no active template is linked to the destination
    (labels/kiosk_templates.py). Each template once, with every reason it
    matched; design templates come down as printer code with their
    {placeholder} tokens intact, except a label builder template: its DPI
    children come down (never the parent), each with its schema 2 design,
    `code` "" and the parent's name as `family`, and never its sample
    values. The full set every call, no paging.

    Same contract as /sync/containers: 404 `initiative_not_found`, 422
    `bad_initiative` for a non-move, 403 `move_locked` for another move
    under a move password. Gated on kiosk:view."""
    _require_move(actor, initiative_id)
    return await _label_templates_body(db, initiative_id)


async def _label_templates_body(
        db: AsyncSession, initiative_id: uuid.UUID) -> KioskLabelTemplatesSyncOut:
    initiative = await db.get(Initiative, initiative_id)
    if initiative is None:
        raise _err(404, "initiative_not_found")
    if initiative.initiative_type != "move":
        raise _err(422, "bad_initiative")

    picked = await move_template_set(db, initiative)
    vocab = {(v.kind, v.key): v.meta or {} for v in (await db.execute(
        select(LabelVocab).where(LabelVocab.kind.in_(("size", "dpi"))))).scalars()}

    templates: list[KioskLabelTemplateOut] = []
    for template, reasons, move_site_names, scope, family in picked:
        size_meta = vocab.get(("size", template.size_key), {})
        dpi_meta = vocab.get(("dpi", template.dpi_key), {})
        try:
            code, error = template_code(template, size_meta, dpi_meta), None
        except Exception as exc:
            # One bad template never fails the sync (same guard as the
            # label runner): it is listed with no code and the reason.
            logger.warning("kiosk label template %s could not convert: %s",
                           template.id, type(exc).__name__, exc_info=True)
            # Only a ValueError carries a deliberate, safe message; anything
            # else may hold internals, so just its class name goes out.
            code = ""
            error = ((str(exc) or type(exc).__name__) if isinstance(exc, ValueError)
                     else type(exc).__name__)
        templates.append(KioskLabelTemplateOut(
            id=template.id, name=template.name, family=family,
            label_type=template.label_type,
            size_key=template.size_key, dpi_key=template.dpi_key,
            language_key=template.language_key, version=template.version,
            updated_at=template.updated_at, move_site_names=move_site_names,
            reasons=sorted(reasons), code=code,
            generation_rules=template.generation_rules or {},
            width_in=size_meta.get("width_in"), height_in=size_meta.get("height_in"),
            dots=dpi_meta.get("dots"), error=error,
            kind=template.kind,
            design=(template.design if template.kind == "design" else None),
            scope=scope, schema_version=design_schema(template)))

    return KioskLabelTemplatesSyncOut(
        initiative_id=initiative.id, generated_at=datetime.now(UTC), templates=templates)


# ── Label Station setup: fonts + mock test label (kiosk:view) ───────
# Spec docs/superpowers/specs/2026-10-19-label-station-printing-design.md.
# Same access as /sync/label-templates. No station-key twins: setup always
# has a person signed in.

async def _label_move(db: AsyncSession, initiative_id: uuid.UUID) -> Initiative:
    initiative = await db.get(Initiative, initiative_id)
    if initiative is None:
        raise _err(404, "initiative_not_found")
    if initiative.initiative_type != "move":
        raise _err(422, "bad_initiative")
    return initiative


async def _label_vocab(db: AsyncSession) -> dict[tuple[str, str], dict]:
    return {(v.kind, v.key): v.meta or {} for v in (await db.execute(
        select(LabelVocab).where(LabelVocab.kind.in_(("size", "dpi"))))).scalars()}


async def _move_font_names(db: AsyncSession, initiative: Initiative) -> set[str]:
    """Every E: font the move's template set references (upper-cased): in
    the compiled code, or the fonts a schema 2 design's text uses. A
    template that can't convert contributes nothing — the label-templates
    sync lists it with its error."""
    vocab = await _label_vocab(db)
    names: set[str] = set()
    for picked in await move_template_set(db, initiative):
        template = picked.template
        if design_schema(template) >= 2:
            names |= design_fonts(template.design)
            continue
        try:
            code = template_code(template, vocab.get(("size", template.size_key), {}),
                                 vocab.get(("dpi", template.dpi_key), {}))
        except Exception:
            logger.warning("kiosk label fonts: template %s could not convert",
                           template.id, exc_info=True)
            continue
        names |= fonts_used(code)
    return names


@router.get("/labels/fonts", response_model=KioskLabelFontsOut)
async def kiosk_label_fonts(
    db: DbSession,
    initiative_id: uuid.UUID = Query(...),
    actor: AuthContext = require_permission("kiosk", "view"),
) -> KioskLabelFontsOut:
    """The printer fonts the move's label template set references: library
    fonts (not deleted) in `fonts`, natural by name, and referenced names
    the library doesn't have in `missing`. A `resident` font is built into
    the printer: the station only checks it is there. Same contract as
    /sync/label-templates (404 / 422 `bad_initiative` / 403 `move_locked`)."""
    _require_move(actor, initiative_id)
    initiative = await _label_move(db, initiative_id)
    names = await _move_font_names(db, initiative)
    fonts = []
    if names:
        fonts = (await db.execute(
            select(LabelFont)
            .where(LabelFont.name.in_(sorted(names)), LabelFont.deleted_at.is_(None))
            .order_by(natural(LabelFont.name)))).scalars().all()
    found = {f.name.upper() for f in fonts}
    return KioskLabelFontsOut(
        fonts=[KioskLabelFontOut(id=f.id, name=f.name, size=f.size_bytes, resident=f.resident)
               for f in fonts],
        missing=sorted(names - found, key=natural_key))


@router.get("/labels/fonts/{font_id}/content")
async def kiosk_label_font_content(
    font_id: uuid.UUID, db: DbSession,
    initiative_id: uuid.UUID = Query(...),
    actor: AuthContext = require_permission("kiosk", "view"),
) -> Response:
    """A font's raw TTF bytes for the station to push to its printer
    (`~DY`) — only when the move's templates reference that font. Any
    other font, a deleted one, or an unknown id is 404 `font_not_found`,
    so a move-password session can never fetch another font. The resident
    font is never served (403 `font_not_servable`): it is never installed."""
    _require_move(actor, initiative_id)
    initiative = await _label_move(db, initiative_id)
    font = await db.get(LabelFont, font_id)
    if (font is None or font.deleted_at is not None
            or font.name.upper() not in await _move_font_names(db, initiative)):
        raise _err(404, "font_not_found")
    if font.resident or resident_object(font.name):
        raise _err(403, "font_not_servable")
    data = await get_object(font.storage_key)
    return Response(content=data, media_type=font.content_type or "font/ttf",
                    headers={"Content-Disposition": f'attachment; filename="{font.name}"'})


@router.post("/labels/test-render", response_model=KioskTestRenderOut)
async def kiosk_label_test_render(
    body: KioskTestRenderIn, db: DbSession,
    actor: AuthContext = require_permission("kiosk", "view"),
) -> KioskTestRenderOut:
    """One mock-data test label: the template filled with MOCK_VALUES
    (plus its generation_rules) and rendered by the label generator's own
    `render_label`, so the station never fills placeholders itself. A
    schema 2 design (a label builder child) gets the builder's mock values
    instead (labels.fields.mock_field_values), never its own samples. The
    template must be in the move's (active) set — 404 `template_not_found`
    otherwise — and `dpi_key` must be the template's own (422
    `dpi_mismatch`). A design that can't convert is 422
    `template_unconvertible`. A read made through POST, so it is exempt
    from read-only mode."""
    _require_move(actor, body.initiative_id)
    initiative = await _label_move(db, body.initiative_id)
    template: LabelTemplate | None = next(
        (p.template for p in await move_template_set(db, initiative)
         if p.template.id == body.template_id),
        None)
    if template is None:
        raise _err(404, "template_not_found")
    if template.dpi_key != body.dpi_key:
        raise _err(422, "dpi_mismatch", template_dpi_key=template.dpi_key)
    try:
        zpl = await render_mock_label(db, template)
    except MockRenderError:
        raise _err(422, "template_unconvertible") from None
    return KioskTestRenderOut(zpl=zpl, template_name=template.name)


@router.get("/sync/client-assets", response_model=KioskClientAssetsSyncOut)
async def sync_client_assets(
    db: DbSession,
    initiative_id: uuid.UUID = Query(...),
    actor: AuthContext = require_kiosk_data(),
) -> KioskClientAssetsSyncOut:
    """Every asset of this move's client that is NOT on this move, so a
    laptop can tell a sighting from a stranger: one row per asset-and-move
    pair for the client's OTHER moves, plus one row (null move fields) per
    other client asset (`Asset.client_id`) not already listed: on no move,
    or only on archived moves, projects/events or another client's moves. Each row carries
    the asset model's make and model. An asset also on this move never
    appears. A move with no client gets []; another client's assets never
    appear. Only moves count (not projects or events); archived moves and
    archived assets are left out; completed and cancelled moves are KEPT,
    since an asset from a finished move is still an off-move sighting.
    Same lock as the other sync routes (403 `move_locked`)."""
    _require_move(actor, initiative_id)
    return await _client_assets_body(db, initiative_id)


async def _client_assets_body(
        db: AsyncSession, initiative_id: uuid.UUID) -> KioskClientAssetsSyncOut:
    initiative = await db.get(Initiative, initiative_id)
    if initiative is None:
        raise _err(404, "initiative_not_found")
    if initiative.initiative_type != "move":
        raise _err(422, "bad_initiative")
    assets: list[KioskClientAssetOut] = []
    if initiative.client_id is not None:
        on_selected = select(InitiativeAsset.asset_id).where(
            InitiativeAsset.initiative_id == initiative.id)
        other_moves = (await db.execute(
            select(Asset, AssetModel.make, AssetModel.model,
                   Initiative.id, Initiative.name)
            .join(InitiativeAsset, InitiativeAsset.asset_id == Asset.id)
            .join(Initiative, Initiative.id == InitiativeAsset.initiative_id)
            .outerjoin(AssetModel, AssetModel.id == Asset.model_id)
            .where(Initiative.client_id == initiative.client_id,
                   Initiative.id != initiative.id,
                   Initiative.initiative_type == "move",
                   Initiative.archived_at.is_(None),
                   Asset.archived_at.is_(None),
                   Asset.id.not_in(on_selected)))).all()
        # Every other live client asset not already listed with one of the
        # client's other moves: no links at all, or only archived moves,
        # projects/events, or another client's moves. Null move fields.
        listed = {a.id for a, *_ in other_moves}
        no_move = [r for r in (await db.execute(
            select(Asset, AssetModel.make, AssetModel.model)
            .outerjoin(AssetModel, AssetModel.id == Asset.model_id)
            .where(Asset.client_id == initiative.client_id,
                   Asset.archived_at.is_(None),
                   Asset.id.not_in(on_selected)))).all()
            if r[0].id not in listed]
        rows = ([(a, mk, md, iid, iname) for a, mk, md, iid, iname in other_moves]
                + [(a, mk, md, None, None) for a, mk, md in no_move])
        # legacy_id first (nulls last, like the SQL order), then move name.
        rows.sort(key=lambda r: (
            r[0].legacy_id is None, r[0].legacy_id or 0,
            r[4] is None, natural_key(r[4] or ""), str(r[3] or ""), str(r[0].id)))
        assets = [KioskClientAssetOut(
            id=a.id, asset_id=str(a.legacy_id) if a.legacy_id is not None else "",
            name=a.name, rfid=a.rfid_tag, serial_number=a.serial_number,
            make=mk, model=md, initiative_id=iid, initiative_name=iname)
            for a, mk, md, iid, iname in rows]
    return KioskClientAssetsSyncOut(
        initiative_id=initiative.id, client_id=initiative.client_id,
        generated_at=datetime.now(UTC), assets=assets)


async def _station_sync_device(
    request: Request, db: AsyncSession, serial: str,
    initiative_id: uuid.UUID | None, *,
    types: tuple[str, ...] = station_keys.UPLOAD_STATION_TYPES,
) -> Device:
    """Station sync serves only the move the key was issued for, and by
    default only an RFID, Label or Dock Station (a Time Clock key is 403
    wrong_station_type). A Time Clock key, where `types` admits one, may
    leave `initiative_id` out (its move is optional); any other key must
    name its own move (absent is `move_locked`)."""
    device = await station_device(request, db, serial, types=types)
    if initiative_id is None and device.station_type == station_keys.TIMECLOCK:
        return device
    if initiative_id is None or device.station_key_initiative_id != initiative_id:
        raise _err(403, "move_locked")
    return device


@router.get("/station/sync/assets", response_model=KioskAssetsSyncOut)
async def station_sync_assets(
    request: Request, db: DbSession, serial: str = Query(...),
    initiative_id: uuid.UUID = Query(...),
) -> KioskAssetsSyncOut:
    """Station-key twin of /sync/assets, for the key move only."""
    await _station_sync_device(request, db, serial, initiative_id)
    return await _assets_body(db, initiative_id)


@router.get("/station/sync/containers", response_model=KioskContainersSyncOut)
async def station_sync_containers(
    request: Request, db: DbSession, serial: str = Query(...),
    initiative_id: uuid.UUID = Query(...),
) -> KioskContainersSyncOut:
    """Station-key twin of /sync/containers, for the key move only."""
    await _station_sync_device(request, db, serial, initiative_id)
    return await _containers_body(db, initiative_id)


@router.get("/station/sync/label-templates", response_model=KioskLabelTemplatesSyncOut)
async def station_sync_label_templates(
    request: Request, db: DbSession, serial: str = Query(...),
    initiative_id: uuid.UUID = Query(...),
) -> KioskLabelTemplatesSyncOut:
    """Station-key twin of /sync/label-templates, for the key move only."""
    await _station_sync_device(request, db, serial, initiative_id)
    return await _label_templates_body(db, initiative_id)


@router.get("/station/sync/people", response_model=KioskPeopleSyncOut)
async def station_sync_people(
    request: Request, db: DbSession, serial: str = Query(...),
    initiative_id: uuid.UUID | None = Query(None),
) -> KioskPeopleSyncOut:
    """Station-key twin of /sync/people, for the key move only. Same data and
    the same accepted-risk note as /kiosk/sync/people, served under the
    station key instead of a person session. A Time Clock key may call it
    too, with `initiative_id` left out or equal to its key move (it looks
    up whoever badges in); an RFID, Label or Dock key must name its move."""
    await _station_sync_device(request, db, serial, initiative_id,
                               types=station_keys.STATION_TYPES)
    return await _people_body(db)


@router.get("/station/sync/client-assets", response_model=KioskClientAssetsSyncOut)
async def station_sync_client_assets(
    request: Request, db: DbSession, serial: str = Query(...),
    initiative_id: uuid.UUID = Query(...),
) -> KioskClientAssetsSyncOut:
    """Station-key twin of /sync/client-assets, for the key move only. It
    feeds the RFID or Dock Station's off-move alarm, so a Label Station's key
    is refused."""
    device = await _station_sync_device(request, db, serial, initiative_id)
    if device.station_type not in station_keys.READER_STATION_TYPES:
        raise _err(403, "not_rfid_station")
    return await _client_assets_body(db, initiative_id)


# ── scan ingest (kiosk:view) ─────────────────────────────────────────


@router.post("/scans", response_model=KioskScanBatchOut)
async def ingest_scans(
    body: KioskScanBatchIn, db: DbSession,
    actor: AuthContext = require_kiosk_data(),
) -> KioskScanBatchOut:
    """Take a batch of scans off a kiosk and write them into `raw_scans`
    — the same inbox the scan-matching worker drains. The kiosk sends
    only scans it already matched against its local copy of the move
    (its `asset_id` rides along as information); the server re-matches
    `scanned_value` from scratch, so a stale local database can never
    mis-attribute a scan.

    Each row is written fresh — `match_attempted_at` NULL, which is
    exactly what `scans/worker.py::run_once` selects on — with
    `device_id` = the kiosk's Device name (the reader/kiosk identity
    string raw_scans has always carried), `operator_id` = the signed-in
    person, `source` = "kiosk", and site / move / checkpoint taken from
    the scan when it carries them and from the kiosk's own setup when it
    does not. The checkpoint lands in both `status` (the FK'd column the
    matcher copies into processed_scans and status rules trigger on) and
    `scan_status` (what the device reported, kept verbatim).

    Idempotent on the kiosk-generated `client_scan_id`: a batch the
    kiosk retries because it never saw the response reports every scan as
    accepted again, so the kiosk can clear its outbox, and no scan is
    processed twice. A scan still waiting in raw_scans is not stored
    again; one the worker has already processed is stored and then
    dropped by the worker, running no rule.

    A scan naming a site, move, checkpoint, or scan type the server does
    not know is rejected on its own (`bad_site` / `bad_initiative` /
    `bad_status` / `bad_scan_type`) and the rest of the batch still
    lands — one bad row from a stale kiosk must not cost
    a truckload of scans. The whole batch fails only on an unknown kiosk
    (404), a malformed body (422), or read-only mode (423 — this writes,
    so it is not exempt).

    A checkpoint is only required to exist, not to still be active: a
    status someone deactivated mid-move must not start dropping scans.

    Under a move-password session every scan must land on that move: one
    whose move (its own, else the kiosk's setup) is any other — or none —
    is rejected on its own as `move_locked`, like the other per-row codes.
    """
    device = await db.scalar(select(Device).where(Device.serial == body.serial))
    if device is None or device.device_type != "kiosk":
        raise _err(404, "device_not_found")
    return await _store_scan_batch(
        db, device, body.scans, operator_id=actor.person.id,
        allowed_moves=None, locked=actor.session.initiative_id,
        inactive_moves=set())


async def _store_scan_batch(
    db: AsyncSession, device: Device, scans: list[KioskScanIn], *,
    operator_id: uuid.UUID | None, allowed_moves: set[uuid.UUID] | None,
    locked: uuid.UUID | None, inactive_moves: set[uuid.UUID],
    allowed_sites: set[uuid.UUID] | None = None, rfid_only: bool = False,
    audit_via: str | None = None, off_move_allowed: bool = False,
    barcode_only: bool = False, forced_status: str | None = None,
) -> KioskScanBatchOut:
    """Validate and store one scan batch for `device`; shared by the
    person route (POST /kiosk/scans) and the station-key route.

    `locked` is a move-password session's move; `allowed_moves` is the
    set of moves a station key covers. A scan's move is its own
    `initiative_id`, else the device's setup move. Outside `locked` /
    `allowed_moves` it is `move_locked`; in `inactive_moves` (completed,
    cancelled or archived) it is `move_inactive`. `rfid_only` (or
    `barcode_only`) rejects other scan types (`bad_scan_type`);
    `forced_status` overrides every scan's status; `allowed_sites`, when given, must
    contain a scan's effective site (`bad_site`, checked after the move
    checks). `off_move` is stored only when `off_move_allowed` (a station
    upload); the person route always stores False. Commits."""
    now = datetime.now(UTC)
    # One lookup per reference kind for the whole batch, not per scan.
    site_ids = {s.site_id for s in scans if s.site_id is not None}
    initiative_ids = {s.initiative_id for s in scans if s.initiative_id is not None}
    status_keys = {s.scan_status for s in scans
                   if s.scan_status is not None and forced_status is None}
    known_sites = set(await db.scalars(
        select(Site.id).where(Site.id.in_(site_ids)))) if site_ids else set()
    known_initiatives = set(await db.scalars(
        select(Initiative.id).where(
            Initiative.id.in_(initiative_ids)))) if initiative_ids else set()
    known_statuses = set(await db.scalars(
        select(StatusValue.key).where(
            StatusValue.record_type == "asset",
            StatusValue.key.in_(status_keys)))) if status_keys else set()
    scan_type_keys = {s.scan_type for s in scans}
    known_scan_types = set(await db.scalars(
        select(StatusValue.key).where(
            StatusValue.record_type == "scan",
            StatusValue.key.in_(scan_type_keys)))) if scan_type_keys else set()

    accepted: list[uuid.UUID] = []
    rejected: list[KioskScanRejected] = []
    rows: list[dict] = []
    for scan in scans:
        if scan.scan_type not in known_scan_types or (
                (rfid_only and scan.scan_type != "rfid")
                or (barcode_only and scan.scan_type != "barcode")):
            code = "bad_scan_type"
        elif scan.site_id is not None and scan.site_id not in known_sites:
            code = "bad_site"
        elif (scan.initiative_id is not None
                and scan.initiative_id not in known_initiatives):
            code = "bad_initiative"
        elif (forced_status is None and scan.scan_status is not None
                and scan.scan_status not in known_statuses):
            code = "bad_status"
        elif (locked is not None
                and (scan.initiative_id or device.current_initiative_id) != locked):
            code = "move_locked"
        elif (allowed_moves is not None
                and (scan.initiative_id or device.current_initiative_id)
                not in allowed_moves):
            code = "move_locked"
        elif (scan.initiative_id or device.current_initiative_id) in inactive_moves:
            code = "move_inactive"
        elif allowed_sites is not None and (
                (scan.site_id or device.site_id) not in allowed_sites):
            # After the move checks, so another move's scan reads
            # move_locked. The sites are the key move's origin/destination
            # as they are NOW: editing them makes station scans at the old
            # site reject as bad_site.
            code = "bad_site"
        else:
            code = ""
        if code:
            rejected.append(KioskScanRejected(
                client_scan_id=scan.client_scan_id, code=code))
            continue
        checkpoint = forced_status or scan.scan_status or device.scan_status
        rows.append({
            "scanned_value": scan.scanned_value,
            "scan_type": scan.scan_type,
            "status": checkpoint,
            "scan_status": checkpoint,
            "scanned_at": scan.scanned_at,
            "device_id": device.name,
            "operator_id": operator_id,
            "off_move": scan.off_move and off_move_allowed,
            "site_id": scan.site_id or device.site_id,
            "initiative_id": scan.initiative_id or device.current_initiative_id,
            "source": "kiosk",
            "client_scan_id": scan.client_scan_id,
            # the kiosk's own local match, kept for troubleshooting; the
            # worker still re-matches the value from scratch
            "kiosk_asset_id": scan.asset_id,
        })
        accepted.append(scan.client_scan_id)

    if rows:
        # DO NOTHING against the partial unique index: a retried batch (or
        # two kiosks racing the same outbox) adds no second raw row, and the
        # scan still counts as accepted above. A resend of a scan already
        # processed does insert; the scan worker drops it.
        await db.execute(pg_insert(RawScan).values(rows).on_conflict_do_nothing(
            index_elements=["client_scan_id"],
            index_where=text("client_scan_id IS NOT NULL")))
        await signal_raw_scans(db)

    # last_seen_at only: updated_at means "this kiosk's configuration
    # changed", and ingesting scans does not change it.
    device.last_seen_at = now
    audit(db, actor_id=operator_id, entity_type="device",
          entity_id=str(device.id), action="kiosk_scans",
          changes={"accepted": len(accepted), "rejected": len(rejected),
                   **({"via": audit_via} if audit_via else {})})
    await db.commit()
    return KioskScanBatchOut(accepted=accepted, rejected=rejected)


@router.post("/station/scans", response_model=KioskStationScanBatchOut)
async def station_ingest_scans(
    body: KioskStationScanBatchIn, request: Request, db: DbSession,
) -> KioskStationScanBatchOut:
    """Scans an unattended laptop kiosk uploads under its station
    key (RFID scans from an RFID or Dock Station; Labeled barcode scans from a
    Label Station, which never records off-move scans) (`Authorization: Station <key>`), no person session needed. Stored
    exactly like `POST /kiosk/scans` but with no operator. The key covers
    one move: a scan for any other is `move_locked`, and one for that move
    once it is completed, cancelled or archived is `move_inactive`. The
    reply carries the device's pending Clear Setup id, like the heartbeat,
    so the laptop learns it was cleared even with nobody signed in."""
    device = await station_device(request, db, body.serial)
    await enforce_read_only_config(db, request)
    move = device.station_key_initiative_id
    allowed = {move} if move is not None else set()
    inactive: set[uuid.UUID] = set()
    sites: set[uuid.UUID] = set()
    if move is not None:
        init = await db.get(Initiative, move)
        if init is not None:
            sites = {x for x in (init.origin_site_id, init.destination_site_id)
                     if x is not None}
        if init is not None and (init.status in HISTORICAL_INITIATIVE_STATUSES
                                 or init.archived_at is not None):
            inactive.add(move)
    label = device.station_type == "label"
    out = await _store_scan_batch(
        db, device, body.scans, operator_id=None, allowed_moves=allowed,
        locked=None, inactive_moves=inactive, allowed_sites=sites,
        rfid_only=not label, barcode_only=label,
        forced_status=LABEL_STATION_SCAN_STATUS if label else None,
        audit_via="station_key", off_move_allowed=not label)
    return KioskStationScanBatchOut(
        accepted=out.accepted, rejected=out.rejected,
        clear_setup=device.setup_clear_id)


@router.post("/station/heartbeat", response_model=KioskStationHeartbeatOut)
async def station_heartbeat(
    body: KioskStationHeartbeatIn, request: Request, db: DbSession,
) -> KioskStationHeartbeatOut:
    """An RFID or Dock Station's telemetry under its station key
    (`Authorization: Station <key>`), no person session needed. Stamps
    `last_seen_at` (and `version` when sent) and applies the paired reader's
    snapshot with no person actor. It never renews registration and never
    touches the session fields or `raw_info`; a bad reader never fails the
    beat. Read-only mode refuses it with 423, like `/kiosk/heartbeat`. The
    reply carries the pending Clear Setup id."""
    device = await station_device(request, db, body.serial)
    await enforce_read_only_config(db, request)
    # re-read under FOR UPDATE for the config merge (see /kiosk/heartbeat),
    # then recheck what station_device verified: a key revoked or replaced,
    # or a device repurposed, in between is refused
    key_hash = device.station_key_hash
    device = await db.scalar(select(Device).where(Device.id == device.id)
                             .with_for_update()
                             .execution_options(populate_existing=True))
    if (device is None or device.station_key_hash is None
            or device.station_key_hash != key_hash
            or device.sub_type != "laptop"
            or device.station_type not in station_keys.READER_STATION_TYPES):
        raise HTTPException(status_code=401, detail={"code": "station_key_invalid"},
                            headers={"WWW-Authenticate": "Bearer"})
    now = datetime.now(UTC)
    device.last_seen_at = now
    device.updated_at = now
    if body.version is not None:
        device.version = body.version
    if body.reader is not None:
        await apply_reader_report(db, kiosk=device, report=body.reader, actor_id=None)
    sync = await _sync_config(db, device, body.config, body.config_changed_at,
                              body.config_applied_version, now=now, actor_id=None)
    await db.commit()
    return KioskStationHeartbeatOut(
        registration=registration_state(device.token_expires_at, now),
        token_expires_at=device.token_expires_at,
        clear_setup=device.setup_clear_id, **sync)


# ── RFID enroll (kiosk:view) ─────────────────────────────────────────

RFID_LENGTH = 24    # the house stored format: 24 characters, zero-padded


def normalize_rfid(raw: str) -> str:
    """The house RFID format, enforced here and not taken on trust from
    the kiosk (which normalizes the same way so the operator sees what
    will be stored): whitespace stripped — inside as well as around, a
    reader may space-separate an EPC — upper-cased, alphanumeric only,
    then left-padded with zeros to exactly 24 characters. `displayRfid`
    strips that padding again for display; the stored value keeps it, so
    a tag read as "100348" and one read as its padded EPC are one row."""
    tag = "".join(raw.split()).upper()
    if not tag or not tag.isascii() or not tag.isalnum():
        raise _err(422, "bad_rfid")
    if len(tag) > RFID_LENGTH:
        raise _err(422, "rfid_too_long")
    return tag.rjust(RFID_LENGTH, "0")


@router.post("/assets/{asset_id}/rfid", response_model=KioskRfidEnrollOut)
async def enroll_rfid(
    asset_id: uuid.UUID, body: KioskRfidEnrollIn, db: DbSession,
    actor: AuthContext = require_kiosk_data(),
) -> KioskRfidEnrollOut:
    """Write an RFID tag onto an asset from the kiosk's RFID Enroll
    screen, and record the physical scan that produced it — both in one
    transaction, so an asset is never tagged without the scan (or the
    other way round).

    The tag is normalized server-side (`normalize_rfid`): the kiosk does
    the same padding so the operator can see what will be stored, but
    nothing the kiosk sends is trusted. `rfid_tag` is unique across
    assets (the `assets_rfid_uniq` partial index), so a tag already on
    another asset is a 409 naming that asset rather than a constraint
    error the screen cannot explain. The same tag on THIS asset is a
    success with `already_had_tag`: nothing changed, so there is no
    audit row — but the scan is still written, because the operator
    really did wave a tag at a reader.

    The scan is one `raw_scans` row shaped exactly like /kiosk/scans
    writes them (`scan_type='rfid'`, the configured checkpoint in both
    `status` and `scan_status`, `source='kiosk'`, the Device's name as
    `device_id`), fresh for the scan-matching worker, and idempotent on
    the kiosk's `client_scan_id` — a retried save records one scan. That
    covers the scan only: the tag is written by this call, so a retry
    after the tag was changed again writes this one back.

    The checkpoint must be an asset status (422 `bad_status`), active or
    not: like /kiosk/scans, an inactive status is only left out of the
    pickers and is still recorded when a kiosk names it (Jimmy,
    2026-11-27). Not read-only exempt — this writes real data the kiosk
    can retry."""
    tag = normalize_rfid(body.rfid_tag)
    device = await _kiosk_device(db, body.serial)
    _require_move(actor, body.initiative_id or device.current_initiative_id)
    asset = await db.get(Asset, asset_id)
    if asset is None or asset.archived_at is not None:
        raise _err(404, "asset_not_found")
    await _require_move_asset(db, actor, asset.id)
    checkpoint = await db.get(StatusValue, ("asset", body.scan_status))
    if checkpoint is None:
        raise _err(422, "bad_status")

    # The kiosk sends its own setup's site and move; a stale kiosk can
    # still name one that has since gone. Checked rather than left to the
    # scan's foreign keys, so that is a 422 the screen can report and not
    # a 500 (/kiosk/scans rejects the same way, per scan).
    if body.site_id is not None and await db.get(Site, body.site_id) is None:
        raise _err(422, "bad_site")
    if (body.initiative_id is not None
            and await db.get(Initiative, body.initiative_id) is None):
        raise _err(422, "bad_initiative")

    holder = await db.scalar(
        select(Asset).where(Asset.rfid_tag == tag, Asset.id != asset.id))
    if holder is not None:
        raise _err(409, "rfid_in_use", asset_id=str(holder.id),
                   asset_name=holder.name)

    now = datetime.now(UTC)
    already_had_tag = (asset.rfid_tag or "").upper() == tag
    if not already_had_tag:
        before = snapshot(asset, ["rfid_tag"])
        asset.rfid_tag = tag
        asset.updated_at = now
        audit(db, actor_id=actor.person.id, entity_type="asset",
              entity_id=str(asset.id), action="kiosk_rfid_enroll",
              changes={**diff(before, snapshot(asset, ["rfid_tag"])),
                       "device": device.name})

    # DO NOTHING against the partial unique index, same as /kiosk/scans:
    # a kiosk retrying a save it never saw the answer to records one scan
    # (if the first was already processed, the scan worker drops this one).
    await db.execute(pg_insert(RawScan).values({
        "scanned_value": tag,
        "scan_type": "rfid",
        "status": checkpoint.key,
        "scan_status": checkpoint.key,
        "scanned_at": now,
        "device_id": device.name,
        "operator_id": actor.person.id,
        "site_id": body.site_id or device.site_id,
        "initiative_id": body.initiative_id or device.current_initiative_id,
        "source": "kiosk",
        "client_scan_id": body.client_scan_id,
        "kiosk_asset_id": asset.id,          # the asset the kiosk named
    }).on_conflict_do_nothing(
        index_elements=["client_scan_id"],
        index_where=text("client_scan_id IS NOT NULL")))
    await signal_raw_scans(db)

    # last_seen_at only: the kiosk's own configuration did not change.
    device.last_seen_at = now
    await db.commit()
    return KioskRfidEnrollOut(
        asset_id=asset.id, asset_name=asset.name,
        asset_tag=str(asset.legacy_id) if asset.legacy_id is not None else "",
        serial_number=asset.serial_number, rfid_tag=tag,
        already_had_tag=already_had_tag)


# ── asset lookup (kiosk:view, read-only) ──────────────────────────────
# Declared before any /assets/{asset_id} GET, so "lookup" is never parsed
# as an asset id.


@router.get("/assets/lookup", response_model=KioskAssetLookupOut)
async def kiosk_asset_lookup(
    db: DbSession,
    serial: str = Query(...),
    q: str = Query(..., max_length=200),
    actor: AuthContext = require_kiosk_data(),
) -> KioskAssetLookupOut:
    """Find devices for the kiosk's Asset Lookup screen by a typed or
    scanned value: exact asset tag, serial or RFID first (a value that is
    one device's asset tag and another's RFID returns both), a part-name
    search only when nothing matched exactly; at most 25, `truncated`
    when more exist (services/asset_lookup.find_assets).

    The reach comes from the registered kiosk (`serial`), never from a
    move id the screen sends: a move-password session sees its own move
    only (403 `move_locked` on a kiosk set up for another move); admin and
    above (rank 60) see their portal `assets:view` scope plus the kiosk's
    move; anyone below admin sees the kiosk's move plus that move's
    client's devices on its other live moves or on no move (the synced
    set), and nothing on a kiosk with no move. Archived devices never
    match. 404 `device_not_found` for an unknown kiosk.

    Read-only: no scan is recorded, nothing is committed, and the
    kiosk's `last_seen_at` is left alone."""
    device = await _kiosk_device(db, serial)
    _require_move(actor, device.current_initiative_id)
    reach = await lookup_reach(db, device, access=actor.access, person_id=actor.person.id,
                               locked_move_id=actor.session.initiative_id)
    hits, truncated = await find_assets(db, reach, q)
    return KioskAssetLookupOut(matches=[KioskAssetLookupMatch(
        id=h.asset.id, name=h.asset.name,
        asset_tag=str(h.asset.legacy_id) if h.asset.legacy_id is not None else "",
        serial_number=h.asset.serial_number, matched=h.matched) for h in hits],
        truncated=truncated)


@router.get("/assets/{asset_id}", response_model=KioskAssetDetailOut)
async def kiosk_asset_detail(
    asset_id: uuid.UUID,
    db: DbSession,
    serial: str = Query(...),
    actor: AuthContext = require_kiosk_data(),
) -> KioskAssetDetailOut:
    """The Asset Lookup details card: identity plus, for each live move the
    device is on, where it comes from and goes to. Admin and above (rank 60)
    also get `full`: the device's status, its moves with their statuses, and
    its container, truck and location text. The same reach as the lookup;
    a device outside it is 404 `asset_not_found`. Read-only."""
    device = await _kiosk_device(db, serial)
    _require_move(actor, device.current_initiative_id)
    reach = await lookup_reach(db, device, access=actor.access, person_id=actor.person.id,
                               locked_move_id=actor.session.initiative_id)
    asset = await asset_in_reach(db, reach, asset_id)
    if asset is None:
        raise _err(404, "asset_not_found")
    make = model = None
    if asset.model_id is not None:
        mm = (await db.execute(select(AssetModel.make, AssetModel.model)
                               .where(AssetModel.id == asset.model_id))).first()
        if mm is not None:
            make, model = mm
    moves = await asset_moves(db, reach, asset.id)
    site_ids = {s for _, ini in moves for s in (ini.origin_site_id, ini.destination_site_id)
                if s is not None}
    site_names = ({sid: name for sid, name in (await db.execute(
        select(Site.id, Site.name).where(Site.id.in_(site_ids)))).all()}
        if site_ids else {})

    def end(site_id, pod, rack, ru, position) -> KioskAssetEndOut:
        return KioskAssetEndOut(site_name=site_names.get(site_id), pod=pod, rack=rack,
                                ru=ru_plain(ru), position=position)

    routes = [KioskAssetRouteOut(
        initiative_id=ini.id, initiative_name=ini.name,
        source=end(ini.origin_site_id, ia.source_pod, ia.source_rack, ia.source_ru,
                   ia.source_position),
        destination=end(ini.destination_site_id, ia.destination_pod, ia.destination_rack,
                        ia.destination_ru, ia.destination_position))
        for ia, ini in moves]

    full = None
    if reach.admin:
        asset_labels = await asset_statuses(db)
        move_labels = await status_labels(db, "initiative")
        label, color = asset_labels.get(asset.status, (asset.status, UNKNOWN_COLOR))
        placed = (await asset_placements(db, [asset.id], actor.access,
                                         actor.person.id)).get(asset.id)
        full = KioskAssetFullOut(
            status=asset.status, status_label=label, status_color=color,
            moves=[KioskAssetMoveOut(
                initiative_id=ini.id, initiative_name=ini.name, status=ini.status,
                status_label=move_labels.get(ini.status, (ini.status, UNKNOWN_COLOR))[0],
                status_color=move_labels.get(ini.status, (ini.status, UNKNOWN_COLOR))[1])
                for _, ini in moves],
            container_name=placed.container_name if placed else None,
            truck_name=placed.truck_name if placed else None,
            location_detail=asset.location_detail or "")
    return KioskAssetDetailOut(
        id=asset.id, name=asset.name, make=make, model=model,
        make_model=make_model_text(make or "", model or ""),
        asset_tag=str(asset.legacy_id) if asset.legacy_id is not None else "",
        serial_number=asset.serial_number, rfid=asset.rfid_tag, routes=routes, full=full)


@router.get("/assets/{asset_id}/scans", response_model=list[AssetScanItem])
async def kiosk_asset_scans(
    asset_id: uuid.UUID,
    db: DbSession,
    serial: str = Query(...),
    limit: int = Query(50, ge=1, le=500),
    actor: AuthContext = require_kiosk_data(),
    _admin: AuthContext = require_rank(GATE_BYPASS_RANK),
    _scans: AuthContext = require_permission("scans", "view"),
) -> list[AssetScanItem]:
    """Asset Lookup scan history, admin and above only (403 `forbidden`
    below rank 60, or without `scans:view`, before any lookup). The same rows as the portal's
    /scans/asset/{id}, for a device in the kiosk's reach (404
    `asset_not_found` otherwise); `[]` when it is on no live move.
    Read-only."""
    device = await _kiosk_device(db, serial)
    _require_move(actor, device.current_initiative_id)
    reach = await lookup_reach(db, device, access=actor.access, person_id=actor.person.id,
                               locked_move_id=actor.session.initiative_id)
    asset = await asset_in_reach(db, reach, asset_id)
    if asset is None:
        raise _err(404, "asset_not_found")
    if not await asset_moves(db, reach, asset.id):
        return []
    return await asset_scan_history(db, asset.id, limit)


# ── containers: pack / unpack (kiosk:view) ───────────────────────────


def _container_asset_row(asset: Asset) -> KioskContainerAssetRow:
    return KioskContainerAssetRow(
        id=asset.id, name=asset.name,
        asset_tag=str(asset.legacy_id) if asset.legacy_id is not None else "",
        serial_number=asset.serial_number, rfid=asset.rfid_tag)


async def _current_membership(
    db: AsyncSession, asset_id: uuid.UUID,
) -> tuple[ContainerAsset | None, Container | None]:
    """Where the asset is now, as (membership, the container holding it): at
    most one row, by the unique constraint on `container_assets.asset_id`."""
    current = (await db.execute(
        select(ContainerAsset, Container)
        .join(Container, Container.id == ContainerAsset.container_id)
        .where(ContainerAsset.asset_id == asset_id))).first()
    return current if current else (None, None)


async def _pack_asset(
    db: AsyncSession, container: Container, asset: Asset,
    membership: ContainerAsset | None, holder: Container | None, *,
    actor_id: uuid.UUID | None, device: Device, now: datetime,
    added_at: datetime | None = None, audit_extra: dict | None = None,
) -> KioskContainerRef | None:
    """Put `asset` into `container`, which must not already hold it; shared by
    the Containers screen's pack and the Dock Station's pass. An asset held
    elsewhere is MOVED: its old membership goes and the container it came
    from is returned (None when it was in none). `added_at` stamps the new
    membership when given (else the server default); one
    `kiosk_container_pack` audit row records it, with `audit_extra` merged
    into its changes. Does not commit."""
    moved_from: KioskContainerRef | None = None
    if membership is not None:
        moved_from = KioskContainerRef(id=holder.id, name=holder.name)
        # Delete before insert, and flush, so the unique index on
        # asset_id never sees both rows at once.
        await db.delete(membership)
        await db.flush()
        holder.updated_at = now
    row = ContainerAsset(container_id=container.id, asset_id=asset.id, added_by=actor_id)
    if added_at is not None:
        row.added_at = added_at
    db.add(row)
    container.updated_at = now
    audit(db, actor_id=actor_id, entity_type="container",
          entity_id=str(container.id), action="kiosk_container_pack",
          changes={"asset_id": str(asset.id), "asset_name": asset.name,
                   "from_container": moved_from.name if moved_from else None,
                   "device": device.name, **(audit_extra or {})})
    return moved_from


@router.post("/containers/{container_id}/assets",
             response_model=KioskContainerAssetOut)
async def pack_container_asset(
    container_id: uuid.UUID, body: KioskContainerAssetIn, db: DbSession,
    actor: AuthContext = require_kiosk_data(),
) -> KioskContainerAssetOut:
    """Pack an asset into a container, or unpack it out of one, from the
    kiosk's Containers screen — membership and the physical scan that
    produced it, in ONE transaction (the RFID Enroll shape), so an asset
    is never moved without the scan or the other way round.

    `container_assets.asset_id` is UNIQUE: an asset is in at most one
    container. So packing an asset that is already in a different
    container is a MOVE, not an error — the old membership row is
    deleted, the new one inserted, and `moved_from` names where it came
    from so the screen can say so. Packing an asset that is already in
    THIS container is a no-op: nothing changed, so there is no second
    audit row — but the scan is still written, because the operator
    really did wave something at a reader.

    Unpacking an asset that is in some OTHER container is 409
    `not_in_container` naming that container, rather than silently
    emptying it: the operator is holding the wrong crate, and the screen
    says which one is right. Unpacking an asset that is in no container
    is the same 409 with no container named.

    The scan is one `raw_scans` row shaped exactly like /kiosk/scans
    writes them (`scanned_value` and `scan_type` as the kiosk read them,
    the configured checkpoint in both `status` and `scan_status`,
    `source='kiosk'`, the Device's name as `device_id`), fresh for the
    scan-matching worker and idempotent on `client_scan_id`. That
    covers the scan only: the pack/unpack is done by this call, so a retry
    that arrives after the asset has moved again is applied again.

    Like RFID Enroll and /kiosk/scans, the checkpoint must be an asset
    status (422 `bad_status`), active or not: an inactive status is only
    left out of the pickers. Not read-only exempt — this writes."""
    device = await _kiosk_device(db, body.serial)
    _require_move(actor, body.initiative_id or device.current_initiative_id)
    container = await db.get(Container, container_id)
    if container is None or container.archived_at is not None:
        raise _err(404, "container_not_found")
    _require_move(actor, container.initiative_id)
    asset = await db.get(Asset, body.asset_id)
    if asset is None or asset.archived_at is not None:
        raise _err(404, "asset_not_found")
    await _require_move_asset(db, actor, asset.id)
    checkpoint = await db.get(StatusValue, ("asset", body.scan_status))
    if checkpoint is None:
        raise _err(422, "bad_status")

    # A stale kiosk can still name a site or move that has since gone —
    # checked here so that is a reportable 422 and not a 500 out of the
    # scan's foreign keys (/kiosk/scans rejects the same way, per scan).
    if body.site_id is not None and await db.get(Site, body.site_id) is None:
        raise _err(422, "bad_site")
    if (body.initiative_id is not None
            and await db.get(Initiative, body.initiative_id) is None):
        raise _err(422, "bad_initiative")

    membership, holder = await _current_membership(db, asset.id)

    now = datetime.now(UTC)
    moved_from: KioskContainerRef | None = None
    already_there = False

    if body.action == "pack":
        if membership is not None and holder.id == container.id:
            already_there = True
        else:
            moved_from = await _pack_asset(
                db, container, asset, membership, holder,
                actor_id=actor.person.id, device=device, now=now)
    else:
        if membership is None or holder.id != container.id:
            extra = ({"container_id": str(holder.id), "container_name": holder.name}
                     if holder is not None else {})
            raise _err(409, "not_in_container", **extra)
        await db.delete(membership)
        container.updated_at = now
        audit(db, actor_id=actor.person.id, entity_type="container",
              entity_id=str(container.id), action="kiosk_container_unpack",
              changes={"asset_id": str(asset.id), "asset_name": asset.name,
                       "from_container": container.name, "device": device.name})

    # DO NOTHING against the partial unique index, same as /kiosk/scans:
    # a kiosk retrying a call it never saw the answer to records one scan
    # (if the first was already processed, the scan worker drops this one).
    await db.execute(pg_insert(RawScan).values({
        "scanned_value": body.scanned_value,
        "scan_type": body.scan_type,
        "status": checkpoint.key,
        "scan_status": checkpoint.key,
        "scanned_at": now,
        "device_id": device.name,
        "operator_id": actor.person.id,
        "site_id": body.site_id or device.site_id,
        "initiative_id": body.initiative_id or device.current_initiative_id,
        "source": "kiosk",
        "client_scan_id": body.client_scan_id,
        "kiosk_asset_id": asset.id,          # the asset the kiosk named
    }).on_conflict_do_nothing(
        index_elements=["client_scan_id"],
        index_where=text("client_scan_id IS NOT NULL")))
    await signal_raw_scans(db)

    # last_seen_at only: the kiosk's own configuration did not change.
    device.last_seen_at = now
    await db.flush()
    count = await db.scalar(
        select(func.count()).select_from(ContainerAsset)
        .where(ContainerAsset.container_id == container.id)) or 0
    result = KioskContainerAssetOut(
        container=KioskContainerStateOut(
            id=container.id, name=container.name, asset_count=count),
        asset=_container_asset_row(asset),
        action=body.action, moved_from=moved_from, already_there=already_there)
    await db.commit()
    return result


# ── Dock Station passes (station key) ────────────────────────────────


def _dock_pass_replay(stored: DockPass, device: Device) -> KioskDockPassOut:
    """A pass id already done: this device's stored answer, marked replayed;
    another device's pass is 409 `pass_conflict`."""
    if stored.device_id != device.id:
        raise _err(409, "pass_conflict")
    return KioskDockPassOut(**stored.reply, replayed=True,
                            clear_setup=device.setup_clear_id)


@router.post("/station/dock/passes", response_model=KioskDockPassOut)
async def station_dock_pass(
    body: KioskDockPassIn, request: Request, db: DbSession,
) -> KioskDockPassOut:
    """Pack one closed Dock Station pass into its one crate under the
    laptop's station key (`Authorization: Station <key>`), no person session
    needed: membership for every asset in it, in ONE transaction. Only a
    Dock key may call it (403 `wrong_station_type`); read-only mode refuses
    it (423).

    Idempotent on the laptop's `pass_id`: the answer is stored on a
    `dock_passes` row, so a retried send gets it back with `replayed` set
    and changes nothing (another device's pass id is 409 `pass_conflict`).

    The crate must be live (404 `container_not_found`), on the key's move
    (403 `move_locked`), and that move still active (409 `move_inactive`).
    Then per asset, each id once in the order sent: unknown or archived is
    refused `asset_not_found`; off the move's roster is refused
    `not_on_move`; already in this crate is `already_there`; put in another
    crate after the pass closed is refused `changed_since_pass`, so a pass
    held offline never undoes later packing. Anything else is
    packed by the Containers screen's own rule (`moved` out of another
    crate, else `packed`), stamped with the pass time and audited with the
    kiosk's name and no person.

    The pass time is `closed_at` (naive is UTC) but never later than now.
    Packing only adds, and no `raw_scans` are written: the laptop uploads
    its reads as scans on its own. The reply carries the pending Clear Setup
    id, like the heartbeat."""
    device = await station_device(request, db, body.serial, types=(station_keys.DOCK,))
    await enforce_read_only_config(db, request)
    stored = await db.get(DockPass, body.pass_id)
    if stored is not None:
        return _dock_pass_replay(stored, device)
    container = await db.get(Container, body.container_id)
    if container is None or container.archived_at is not None:
        raise _err(404, "container_not_found")
    move = device.station_key_initiative_id
    if move is None or container.initiative_id != move:
        raise _err(403, "move_locked")
    initiative = await db.get(Initiative, move)
    if (initiative is None or initiative.status in HISTORICAL_INITIATIVE_STATUSES
            or initiative.archived_at is not None):
        raise _err(409, "move_inactive")

    now = datetime.now(UTC)
    closed_at = (body.closed_at if body.closed_at.tzinfo is not None
                 else body.closed_at.replace(tzinfo=UTC))
    pass_at = min(closed_at, now)
    # DO NOTHING on the pass id: a twin of this send racing it waits here for
    # the first to commit, inserts nothing, and replays the stored answer.
    claimed = await db.scalar(pg_insert(DockPass).values(
        id=body.pass_id, device_id=device.id, container_id=container.id,
        closed_at=closed_at, reply={},
    ).on_conflict_do_nothing(index_elements=["id"]).returning(DockPass.id))
    if claimed is None:
        stored = await db.scalar(select(DockPass).where(DockPass.id == body.pass_id)
                                 .execution_options(populate_existing=True))
        return _dock_pass_replay(stored, device)

    asset_ids = list(dict.fromkeys(body.asset_ids))   # each once, in the order sent
    assets = {a.id: a for a in await db.scalars(
        select(Asset).where(Asset.id.in_(asset_ids)))}
    roster = set(await db.scalars(select(InitiativeAsset.asset_id).where(
        InitiativeAsset.initiative_id == move,
        InitiativeAsset.asset_id.in_(asset_ids))))
    results: list[KioskDockPassAssetOut] = []
    for asset_id in asset_ids:
        asset = assets.get(asset_id)
        if asset is None or asset.archived_at is not None:
            results.append(KioskDockPassAssetOut(
                asset_id=asset_id, result="refused", reason="asset_not_found"))
            continue
        if asset_id not in roster:
            results.append(KioskDockPassAssetOut(
                asset_id=asset_id, result="refused", reason="not_on_move"))
            continue
        membership, holder = await _current_membership(db, asset_id)
        if membership is not None and holder.id == container.id:
            results.append(KioskDockPassAssetOut(asset_id=asset_id, result="already_there"))
        elif membership is not None and membership.added_at > pass_at:
            results.append(KioskDockPassAssetOut(
                asset_id=asset_id, result="refused", reason="changed_since_pass"))
        else:
            moved_from = await _pack_asset(
                db, container, asset, membership, holder, actor_id=None,
                device=device, now=now, added_at=pass_at,
                audit_extra={"via": "dock_pass", "pass_id": str(body.pass_id)})
            results.append(KioskDockPassAssetOut(
                asset_id=asset_id, result="moved" if moved_from else "packed",
                moved_from=moved_from))

    out = KioskDockPassOut(
        pass_id=body.pass_id,
        container=KioskContainerRef(id=container.id, name=container.name),
        assets=results, clear_setup=device.setup_clear_id)
    await db.execute(update(DockPass).where(DockPass.id == body.pass_id).values(
        reply=out.model_dump(mode="json", include={"pass_id", "container", "assets"})))
    # last_seen_at only: the kiosk's own configuration did not change.
    device.last_seen_at = now
    await db.commit()
    return out


# ── trucks: load / unload (kiosk:view) ───────────────────────────────


@router.get("/sync/trucks", response_model=KioskTrucksSyncOut)
async def sync_trucks(
    db: DbSession,
    initiative_id: uuid.UUID = Query(...),
    actor: AuthContext = require_kiosk_data(),
) -> KioskTrucksSyncOut:
    """Every unarchived truck on this move, for the kiosk's local copy —
    what the Trucks screen's step-one card picker lists and filters.

    Unlike containers and assets, a truck carries NO scannable tag: there
    is no `rfid_tag` on `trucks` and nothing on a trailer to read. So this
    payload is not a match index, it is a picker's row: the name and load
    number the filter narrows on, and the status, driver, and route that
    tell the operator they are standing at the right trailer.

    Scoped exactly the way /sync/containers is — one move, one response,
    no paging (a move has a handful of trucks). Archived trucks are left
    out; a kiosk should not be able to load something the portal retired.

    `container_count` is the count at sync time, for the card's opening
    number; the screen keeps its own live count from there, and every
    load/unload answer carries the server's fresh count anyway.

    404 `initiative_not_found` for an unknown id; 422 `bad_initiative`
    when the initiative is not a move — same contract as /sync/containers
    (including 403 `move_locked` for another move under a move password).
    Gated on kiosk:view, like the rest of this router."""
    _require_move(actor, initiative_id)
    initiative = await db.get(Initiative, initiative_id)
    if initiative is None:
        raise _err(404, "initiative_not_found")
    if initiative.initiative_type != "move":
        raise _err(422, "bad_initiative")

    start = aliased(Site)
    end = aliased(Site)
    rows = (await db.execute(
        select(Truck, start.name, end.name, StatusValue.label)
        .outerjoin(start, start.id == Truck.start_site_id)
        .outerjoin(end, end.id == Truck.end_site_id)
        .outerjoin(StatusValue,
                   (StatusValue.record_type == "truck")
                   & (StatusValue.key == Truck.status))
        .where(Truck.initiative_id == initiative.id,
               Truck.archived_at.is_(None))
        .order_by(natural(Truck.name)))).all()

    ids = [t.id for t, _, _, _ in rows]
    counts = dict((await db.execute(
        select(TruckContainer.truck_id, func.count())
        .where(TruckContainer.truck_id.in_(ids))
        .group_by(TruckContainer.truck_id))).all()) if ids else {}

    return KioskTrucksSyncOut(
        initiative_id=initiative.id, generated_at=datetime.now(UTC),
        trucks=[KioskTruckOut(
            id=t.id, name=t.name, load_number=t.load_number, status=t.status,
            status_label=status_label or t.status, driver_name=t.driver_name,
            start_site_id=t.start_site_id, start_site_name=start_name,
            end_site_id=t.end_site_id, end_site_name=end_name,
            container_count=counts.get(t.id, 0))
            for t, start_name, end_name, status_label in rows])


@router.post("/trucks/{truck_id}/containers",
             response_model=KioskTruckContainerOut)
async def load_truck_container(
    truck_id: uuid.UUID, body: KioskTruckContainerIn, db: DbSession,
    actor: AuthContext = require_kiosk_data(),
) -> KioskTruckContainerOut:
    """Load a container onto a truck, or unload it off one, from the
    kiosk's Trucks screen — the link and the physical scan that produced
    it, in ONE transaction (the Containers shape), so a crate never moves
    without the scan or the other way round.

    Trucks carry CONTAINERS. `truck_containers` is keyed on (truck_id,
    container_id) and there is no asset-to-truck link at all, so an asset
    scanned at the kiosk is resolved to its container there and this
    endpoint only ever sees a container id. A crate rides one truck at a
    time, so loading one that is already on a DIFFERENT truck is a MOVE,
    not an error — the old row is deleted, the new one inserted, and
    `moved_from` names the truck it came off so the screen can say so.
    Loading onto the truck it is already on is a no-op: nothing changed,
    so there is no second audit row — but the scan is still written,
    because the operator really did wave something at a reader.

    Unloading a container that is on some OTHER truck is 409
    `not_on_truck` naming that truck, rather than silently emptying it:
    the operator is at the wrong trailer, and the screen says which one is
    right. Unloading one that is on no truck is the same 409 with no truck
    named.

    The scan is one `raw_scans` row shaped exactly like /kiosk/scans
    writes them (`scanned_value` and `scan_type` as the kiosk read them —
    which may be the ASSET the operator scanned, not the crate that moved
    — the configured checkpoint in both `status` and `scan_status`,
    `source='kiosk'`, the Device's name as `device_id`), fresh for the
    scan-matching worker and idempotent on `client_scan_id`. That
    covers the scan only: the load/unload is done by this call, so a retry
    that arrives after the container has moved again is applied again.

    Like the Containers endpoint, the checkpoint must be an asset status
    (422 `bad_status`), active or not: an inactive status is only left
    out of the pickers.
    `scan_type` is the scan vocabulary itself (422 `bad_scan_type`). Not
    read-only exempt — this writes."""
    device = await _kiosk_device(db, body.serial)
    _require_move(actor, body.initiative_id or device.current_initiative_id)
    truck = await db.get(Truck, truck_id)
    if truck is None or truck.archived_at is not None:
        raise _err(404, "truck_not_found")
    _require_move(actor, truck.initiative_id)
    container = await db.get(Container, body.container_id)
    if container is None or container.archived_at is not None:
        raise _err(404, "container_not_found")
    _require_move(actor, container.initiative_id)
    checkpoint = await db.get(StatusValue, ("asset", body.scan_status))
    if checkpoint is None:
        raise _err(422, "bad_status")
    scan_type = await db.get(StatusValue, ("scan", body.scan_type))
    if scan_type is None or not scan_type.is_active:
        raise _err(422, "bad_scan_type")

    # A stale kiosk can still name a site or move that has since gone —
    # checked here so that is a reportable 422 and not a 500 out of the
    # scan's foreign keys (/kiosk/scans rejects the same way, per scan).
    if body.site_id is not None and await db.get(Site, body.site_id) is None:
        raise _err(422, "bad_site")
    if (body.initiative_id is not None
            and await db.get(Initiative, body.initiative_id) is None):
        raise _err(422, "bad_initiative")

    # Which truck is carrying this crate now. The primary key allows a
    # crate on two trucks in principle; the kiosk and the portal both
    # treat it as one, so the first row found is the holder.
    current = (await db.execute(
        select(TruckContainer, Truck)
        .join(Truck, Truck.id == TruckContainer.truck_id)
        .where(TruckContainer.container_id == container.id))).first()
    link, holder = current if current else (None, None)

    now = datetime.now(UTC)
    asset_count = await db.scalar(
        select(func.count()).select_from(ContainerAsset)
        .where(ContainerAsset.container_id == container.id)) or 0
    moved_from: KioskTruckRef | None = None
    already_there = False

    if body.action == "load":
        if link is not None and holder.id == truck.id:
            already_there = True
        else:
            if link is not None:
                moved_from = KioskTruckRef(id=holder.id, name=holder.name)
                await db.delete(link)
                await db.flush()
                holder.updated_at = now
            db.add(TruckContainer(truck_id=truck.id, container_id=container.id))
            truck.updated_at = now
            audit(db, actor_id=actor.person.id, entity_type="truck",
                  entity_id=str(truck.id), action="kiosk_truck_load",
                  changes={"container_id": str(container.id),
                           "container_name": container.name,
                           "asset_count": asset_count,
                           "from_truck": moved_from.name if moved_from else None,
                           "device": device.name})
    else:
        if link is None or holder.id != truck.id:
            extra = ({"truck_id": str(holder.id), "truck_name": holder.name}
                     if holder is not None else {})
            raise _err(409, "not_on_truck", **extra)
        await db.delete(link)
        truck.updated_at = now
        audit(db, actor_id=actor.person.id, entity_type="truck",
              entity_id=str(truck.id), action="kiosk_truck_unload",
              changes={"container_id": str(container.id),
                       "container_name": container.name,
                       "asset_count": asset_count,
                       "from_truck": truck.name, "device": device.name})

    # DO NOTHING against the partial unique index, same as /kiosk/scans:
    # a kiosk retrying a call it never saw the answer to records one scan
    # (if the first was already processed, the scan worker drops this one).
    await db.execute(pg_insert(RawScan).values({
        "scanned_value": body.scanned_value,
        "scan_type": scan_type.key,
        "status": checkpoint.key,
        "scan_status": checkpoint.key,
        "scanned_at": now,
        "device_id": device.name,
        "operator_id": actor.person.id,
        "site_id": body.site_id or device.site_id,
        "initiative_id": body.initiative_id or device.current_initiative_id,
        "source": "kiosk",
        "client_scan_id": body.client_scan_id,
    }).on_conflict_do_nothing(
        index_elements=["client_scan_id"],
        index_where=text("client_scan_id IS NOT NULL")))
    await signal_raw_scans(db)

    # last_seen_at only: the kiosk's own configuration did not change.
    device.last_seen_at = now
    await db.flush()
    count = await db.scalar(
        select(func.count()).select_from(TruckContainer)
        .where(TruckContainer.truck_id == truck.id)) or 0
    result = KioskTruckContainerOut(
        truck=KioskTruckStateOut(id=truck.id, name=truck.name,
                                 container_count=count),
        container=KioskTruckContainerRow(id=container.id, name=container.name,
                                         asset_count=asset_count),
        action=body.action, moved_from=moved_from, already_there=already_there)
    await db.commit()
    return result

# ── timeclock (kiosk:view) ───────────────────────────────────────────

# The kiosk punch clock. A worker walks up, is found by badge, RFID, or
# typed name against the synced people list, and is clocked in or out —
# against the move and site from the kiosk's own setup unless the body
# says otherwise. The rows land in `time_entries`, the portal's own time
# tracking, with `source = "kiosk"` and `device_id` naming the kiosk.
#
# Gate: kiosk:view, like the rest of this router — and unlike
# /time/clock-in, which acts strictly on the caller's own person id, these
# act on ANOTHER person. Any kiosk user can therefore punch any worker.
# That is deliberate and matches the physical situation (one shared screen
# on a loading dock, one person tapping it for whoever is in front of
# them); the audit row names the operator, so every punch is attributable.
# See the spec's security notes. Both POSTs write, so neither is
# read-only exempt.
#
# The /kiosk/station/timeclock/* twins serve a signed-out Time Clock
# laptop under its station key instead of a person session. They punch
# with no operator (audit `via: "station_key"`), always against the
# device's own setup, and close any open shift: anyone can punch anywhere.


async def _require_move_asset(db: AsyncSession, actor: AuthContext,
                              asset_id: uuid.UUID) -> None:
    """Under a move-password session the asset must be on that move's
    roster (403 `move_locked` otherwise)."""
    locked = actor.session.initiative_id
    if locked is None:
        return
    on_roster = await db.scalar(select(InitiativeAsset.asset_id).where(
        InitiativeAsset.initiative_id == locked, InitiativeAsset.asset_id == asset_id))
    if on_roster is None:
        raise _err(403, "move_locked")


async def _kiosk_device(db: AsyncSession, serial: str) -> Device:
    device = await db.scalar(select(Device).where(Device.serial == serial))
    if device is None or device.device_type != "kiosk":
        raise _err(404, "device_not_found")
    return device


async def _timeclock_person(db: AsyncSession, person_id: uuid.UUID) -> Person:
    """An archived person is 404, not a punchable worker — the kiosk's
    people sync drops them too, so only a stale local cache asks."""
    person = await db.get(Person, person_id)
    if person is None or person.archived_at is not None:
        raise _err(404, "person_not_found")
    return person


def _person_out(person: Person) -> KioskTimeclockPerson:
    return KioskTimeclockPerson(
        id=person.id, display_name=person.display_name,
        first_name=person.first_name, last_name=person.last_name,
        preferred_name=person.preferred_name,
        avatar_url=presign_get(person.avatar_key), rfid_tag=person.rfid_tag,
        job_title=person.job_title, external_id=person.external_id)


async def _entry_out(db: AsyncSession, entry: TimeEntry) -> KioskTimeclockEntry:
    initiative = (await db.get(Initiative, entry.initiative_id)
                  if entry.initiative_id else None)
    site = await db.get(Site, entry.site_id) if entry.site_id else None
    return KioskTimeclockEntry(
        id=entry.id, started_at=entry.clock_in_at,
        initiative_id=entry.initiative_id,
        initiative_name=initiative.name if initiative else None,
        site_id=entry.site_id, site_name=site.name if site else None)


async def _status_out(
    db: AsyncSession, person: Person, entry: TimeEntry | None, *,
    last_entry: TimeEntry | None = None, tz: ZoneInfo,
    learning: KioskLearningBlock | None = None,
) -> KioskTimeclockStatusOut:
    """`tz` is the kiosk's site zone — it decides where "today" starts
    for today_minutes / today_entries. `learning` rides on the status
    reads only (`_learning_out`)."""
    today_minutes, spans = await timeclock.today_summary(
        db, person.id, tz=tz, now=datetime.now(UTC))
    return KioskTimeclockStatusOut(
        person=_person_out(person),
        clocked_in=entry is not None,
        entry=await _entry_out(db, entry) if entry is not None else None,
        last_entry=None if last_entry is None else KioskTimeclockLastEntry(
            id=last_entry.id, started_at=last_entry.clock_in_at,
            ended_at=last_entry.clock_out_at,
            minutes=timeclock.worked_minutes(last_entry)),
        today_minutes=today_minutes,
        today_entries=[KioskTimeclockTodayEntry(
            clock_in_at=s.clock_in_at, clock_out_at=s.clock_out_at,
            minutes=s.minutes) for s in spans],
        learning=learning)


async def _learning_out(
    db: AsyncSession, person_id: uuid.UUID, initiative_id: uuid.UUID | None,
    site_id: uuid.UUID | None, tz: ZoneInfo,
) -> KioskLearningBlock | None:
    """What the worker still owes for this move (the general set without
    one), "today" being the kiosk's local day. A courtesy like the hours
    line: any failure is logged and reads as nothing outstanding, inside a
    savepoint so the status read carries on — the time clock never stops
    on learning. None with Learning off."""
    if not learning_on():
        return None
    try:
        async with db.begin_nested():
            block = await learning_timeclock.status_block(
                db, person_id, initiative_id, site_id, datetime.now(tz).date())
    except Exception:
        logger.exception("time clock learning block failed for person %s", person_id)
        return None
    return KioskLearningBlock(**block) if block else None


# the most of a rejected override id the clock-in audit keeps
_REJECTED_ID_MAX = 64


async def _claim_override(
    db: AsyncSession, raw_id: object, person: Person, device: Device, tz: ZoneInfo,
) -> tuple[LearningOverride | None, str | None]:
    """The learning override a clock-in names, as (row, rejected id). The
    row when it is that person's, made on this kiosk, today in `tz` and not
    used by another punch; otherwise the punch still goes ahead (the time
    clock never refuses one on learning) and the id comes back to be
    recorded as `learning_override_rejected`. Nothing named, or Learning
    off: (None, None)."""
    if raw_id is None or not learning_on():
        return None, None
    rejected = str(raw_id)[:_REJECTED_ID_MAX]
    try:
        override_id = uuid.UUID(raw_id) if isinstance(raw_id, str) else None
    except ValueError:
        override_id = None
    if override_id is None:
        return None, rejected
    row = await learning_timeclock.claim_override(
        db, override_id, person_id=person.id, device_id=device.id,
        today=datetime.now(tz).date())
    return (row, None) if row is not None else (None, rejected)


async def _open_shift(
    db: AsyncSession, device: Device, person: Person, *,
    actor_id: uuid.UUID | None, initiative_id: uuid.UUID | None,
    site_id: uuid.UUID | None, via: str,
    learning_override: LearningOverride | None = None,
    learning_override_rejected: str | None = None,
) -> TimeEntry:
    """Open `person`'s shift on `device`, stamped now, and audit it
    (`kiosk_clock_in`, `via` "session" or "station_key"). 409
    `already_clocked_in` carries the open entry's id. A claimed
    `learning_override` is linked to the new entry; an id that wasn't
    (`learning_override_rejected`) is only recorded. Not committed."""
    open_entry = await timeclock.open_entry_for(db, person.id)
    if open_entry is not None:
        raise _err(409, "already_clocked_in", entry_id=str(open_entry.id))

    now = datetime.now(UTC)
    try:
        entry = await timeclock.create_open_entry(
            db, person_id=person.id, initiative_id=initiative_id, site_id=site_id,
            clock_in_at=now, created_by=actor_id,
            source="kiosk", device_id=device.id)
    except timeclock.AlreadyClockedIn:
        # the one-open-entry index caught a punch that raced the check above
        racing = await timeclock.open_entry_for(db, person.id)
        raise _err(409, "already_clocked_in",
                   entry_id=str(racing.id) if racing else None) from None

    device.last_seen_at = now
    changes = {"person_id": str(person.id),
               "site_id": str(site_id) if site_id else None,
               "initiative_id": str(initiative_id) if initiative_id else None,
               "device_id": str(device.id), "via": via}
    if learning_override is not None:
        learning_override.time_entry_id = entry.id
        changes["learning_override_id"] = str(learning_override.id)
    if learning_override_rejected is not None:
        changes["learning_override_rejected"] = learning_override_rejected
    audit(db, actor_id=actor_id, entity_type="time_entry",
          entity_id=str(entry.id), action="kiosk_clock_in", changes=changes)
    return entry


async def _close_shift(
    db: AsyncSession, device: Device, person: Person, *,
    actor_id: uuid.UUID | None, via: str,
) -> TimeEntry:
    """Close `person`'s open shift, stamped now, and audit it
    (`kiosk_clock_out`, `via` as in _open_shift). 409 `not_clocked_in`
    when there is none. Any move lock is the caller's check. Not
    committed."""
    entry = await timeclock.open_entry_for(db, person.id)
    if entry is None:
        raise _err(409, "not_clocked_in")
    now = datetime.now(UTC)
    changes = timeclock.close_open_entry(entry, clock_out_at=now, now=now)
    device.last_seen_at = now
    audit(db, actor_id=actor_id, entity_type="time_entry",
          entity_id=str(entry.id), action="kiosk_clock_out",
          changes={**changes, "person_id": str(person.id),
                   "device_id": str(device.id), "via": via})
    return entry


@router.get("/timeclock/{person_id}", response_model=KioskTimeclockStatusOut)
async def timeclock_status(
    person_id: uuid.UUID, db: DbSession,
    serial: str | None = Query(None),
    tz: str | None = Query(None, max_length=64),
    actor: AuthContext = require_permission("kiosk", "view"),
) -> KioskTimeclockStatusOut:
    """Is this person on the clock right now, and since when? The kiosk
    polls this to show the avatar and the running elapsed time.

    When there is no open entry, `last_entry` carries their most
    recently CLOSED entry (ordered by `clock_out_at`), so the "Not
    clocked in" card can say "Last clock-out {time}" — null when they
    have never punched out at all. While clocked in, `last_entry` is
    left null; the card has the open entry to show instead.

    `serial` names the asking kiosk so "today" is its site's day; with no
    site zone (an unknown serial, or none) it is the day in `tz`, the
    kiosk's own zone, and failing that in UTC rather than an error — the
    hours line is a courtesy, not a reason to 404 a status poll."""
    person = await _timeclock_person(db, person_id)
    device = (await db.scalar(select(Device).where(
        Device.serial == serial, Device.device_type == "kiosk"))
        if serial else None)
    zone = await timeclock.site_zone(db, device.site_id if device else None, tz)
    entry = await timeclock.open_entry_for(db, person.id)
    last_entry = (None if entry is not None
                  else await timeclock.last_closed_entry_for(db, person.id))
    # learning: the kiosk's move. With no kiosk known (no serial, or not a
    # kiosk) it falls back to the session's move lock (a move-password
    # sign-in), and to the general set (no move) for a person session
    learning = await _learning_out(
        db, person.id,
        device.current_initiative_id if device else actor.session.initiative_id,
        device.site_id if device else None, zone)
    return await _status_out(db, person, entry, last_entry=last_entry, tz=zone,
                             learning=learning)


@router.post("/timeclock/clock-in", response_model=KioskTimeclockStatusOut)
async def timeclock_clock_in(
    body: KioskClockInIn, db: DbSession,
    actor: AuthContext = require_permission("kiosk", "view"),
) -> KioskTimeclockStatusOut:
    """Open a time entry for the worker at the kiosk. Site and move come
    from the body when given and from the kiosk's setup otherwise; an id
    the server does not know is 422 (`bad_site` / `bad_initiative`)
    rather than 404, since the kiosk may simply be holding a stale copy
    of a setup. 409 `already_clocked_in` carries the open entry's id so
    the kiosk can offer "clock out" instead.

    Always stamped `datetime.now(UTC)` — there is no `at` (see
    `KioskClockInIn`'s docstring): back-dating a punch stays a portal
    action, behind `time:change` + `adjust_reason`, never a kiosk one."""
    device = await _kiosk_device(db, body.serial)
    person = await _timeclock_person(db, body.person_id)
    site_id = body.site_id or device.site_id
    initiative_id = body.initiative_id or device.current_initiative_id
    _require_move(actor, initiative_id)
    if site_id is not None and await db.get(Site, site_id) is None:
        raise _err(422, "bad_site")
    if initiative_id is not None and await db.get(Initiative, initiative_id) is None:
        raise _err(422, "bad_initiative")
    zone = await timeclock.site_zone(db, device.site_id, body.tz)
    override, rejected = await _claim_override(
        db, body.learning_override_id, person, device, zone)
    entry = await _open_shift(db, device, person, actor_id=actor.person.id,
                              initiative_id=initiative_id, site_id=site_id,
                              via="session", learning_override=override,
                              learning_override_rejected=rejected)
    await db.commit()
    return await _status_out(db, person, entry, tz=zone)


@router.post("/timeclock/clock-out", response_model=KioskTimeclockStatusOut)
async def timeclock_clock_out(
    body: KioskClockOutIn, db: DbSession,
    actor: AuthContext = require_permission("kiosk", "view"),
) -> KioskTimeclockStatusOut:
    """Close the worker's open entry (which graduates it to `pending`,
    the timesheet-approval queue — exactly what self-service clock-out
    does). `last_entry` comes back so the kiosk can say "Clocked out
    after 3h 12m" without another call.

    Always stamped `datetime.now(UTC)` — there is no `at` (see
    `KioskClockOutIn`'s docstring), so there is nothing left to validate
    against `clock_in_at` and no `bad_time` error to raise."""
    device = await _kiosk_device(db, body.serial)
    person = await _timeclock_person(db, body.person_id)
    open_entry = await timeclock.open_entry_for(db, person.id)
    if open_entry is not None and open_entry.initiative_id is not None:
        # a move-password kiosk may close a shift on its own move, or one
        # that names no move (a portal self-service punch), never one
        # another move's kiosk opened
        _require_move(actor, open_entry.initiative_id)
    entry = await _close_shift(db, device, person, actor_id=actor.person.id,
                               via="session")
    await db.commit()
    return await _status_out(db, person, None, last_entry=entry,
                             tz=await timeclock.site_zone(db, device.site_id, body.tz))


async def _timeclock_station(request: Request, db: AsyncSession, serial: str) -> Device:
    """The Time Clock laptop holding `serial`'s station key; an RFID or
    Label key is 403 `wrong_station_type`."""
    return await station_device(request, db, serial, types=(station_keys.TIMECLOCK,))


@router.get("/station/timeclock/{person_id}", response_model=KioskTimeclockStatusOut)
async def station_timeclock_status(
    person_id: uuid.UUID, request: Request, db: DbSession,
    serial: str = Query(..., min_length=1, max_length=120),
    tz: str | None = Query(None, max_length=64),
) -> KioskTimeclockStatusOut:
    """Station-key twin of GET /kiosk/timeclock/{person_id}: the same reply,
    with "today" in the station's site zone (else `tz`, else UTC)."""
    device = await _timeclock_station(request, db, serial)
    person = await _timeclock_person(db, person_id)
    entry = await timeclock.open_entry_for(db, person.id)
    last_entry = (None if entry is not None
                  else await timeclock.last_closed_entry_for(db, person.id))
    zone = await timeclock.site_zone(db, device.site_id, tz)
    learning = await _learning_out(db, person.id, device.current_initiative_id,
                                   device.site_id, zone)
    return await _status_out(db, person, entry, last_entry=last_entry, tz=zone,
                             learning=learning)


@router.post("/station/timeclock/clock-in", response_model=KioskTimeclockStatusOut)
async def station_timeclock_clock_in(
    body: KioskStationClockIn, request: Request, db: DbSession,
) -> KioskTimeclockStatusOut:
    """Clock a worker in at a Time Clock station under its station key, no
    person session and no operator (`created_by` and the audit actor are
    null). Move and site always come from the device's setup; either may
    be empty. 409 `already_clocked_in` as the session route. Read-only
    mode refuses it with 423."""
    device = await _timeclock_station(request, db, body.serial)
    await enforce_read_only_config(db, request)
    person = await _timeclock_person(db, body.person_id)
    zone = await timeclock.site_zone(db, device.site_id, body.tz)
    override, rejected = await _claim_override(
        db, body.learning_override_id, person, device, zone)
    entry = await _open_shift(db, device, person, actor_id=None,
                              initiative_id=device.current_initiative_id,
                              site_id=device.site_id, via="station_key",
                              learning_override=override,
                              learning_override_rejected=rejected)
    await db.commit()
    return await _status_out(db, person, entry, tz=zone)


@router.post("/station/timeclock/clock-out", response_model=KioskTimeclockStatusOut)
async def station_timeclock_clock_out(
    body: KioskStationClockIn, request: Request, db: DbSession,
) -> KioskTimeclockStatusOut:
    """Clock a worker out at a Time Clock station under its station key.
    Closes whatever shift is open, whichever move or kiosk opened it (no
    move lock: anyone can punch anywhere). 409 `not_clocked_in` as the
    session route. Read-only mode refuses it with 423."""
    device = await _timeclock_station(request, db, body.serial)
    await enforce_read_only_config(db, request)
    person = await _timeclock_person(db, body.person_id)
    entry = await _close_shift(db, device, person, actor_id=None, via="station_key")
    await db.commit()
    return await _status_out(db, person, None, last_entry=entry,
                             tz=await timeclock.site_zone(db, device.site_id, body.tz))


# ── time clock learning ──────────────────────────────────────────────
#
# A worker with unsigned learning gets a warning before clock-in (the
# kiosk's own step; the server never refuses a punch on learning). From it
# they can email themselves the one-click link, or an admin can let them
# through: learning-override checks the admin's email + password (+ 2FA)
# at the shared screen (learning/timeclock.verify_admin, the /auth/login
# primitives, no session) and the clock-in names the override it got.
# Each comes as a station-key route and a session twin for a signed-in
# kiosk, both on the kiosk's own move and site.
#
# Abuse caps: /auth/login itself has no rate limiter, so these reuse the
# per-process IpRateLimiter with the guessed-secret limit and window of
# routes/auth.py's password-reset checks (password_reset_confirm_rate_limit
# per RESET_WINDOW_SECONDS). Each request reserves its slot before any
# work (so concurrent requests can't all slip past the check) and gives it
# back when it turns out not to count. The override counts refused guesses
# (a wrong password or code), per kiosk device and per client address, so
# a busy station's real overrides are never capped; "Email me the link"
# counts the emails it sends, per kiosk device, so a shift of people with
# nothing outstanding never trips it. Over the cap: 429 `rate_limited`.
override_limiter = IpRateLimiter(
    limit=get_settings().password_reset_confirm_rate_limit, window_seconds=RESET_WINDOW_SECONDS)
learning_link_limiter = IpRateLimiter(
    limit=get_settings().password_reset_confirm_rate_limit, window_seconds=RESET_WINDOW_SECONDS)
# refusals that are a guess at the admin's secrets
_GUESS_CODES = frozenset({learning_timeclock.CREDENTIALS_INVALID, "totp_invalid"})


def _device_bucket(device: Device) -> str:
    return f"device:{device.id}"


# (bucket, start of the window its slot was taken in)
Slots = list[tuple[str, float]]


def _reserve(limiter: IpRateLimiter, buckets: tuple[str, ...]) -> Slots:
    """Take one slot in every bucket, or none (429 `rate_limited`)."""
    taken: Slots = []
    for bucket in buckets:
        window = limiter.reserve(bucket)
        if window is None:
            _release(limiter, taken)
            raise _err(429, "rate_limited")
        taken.append((bucket, window))
    return taken


def _release(limiter: IpRateLimiter, slots: Slots) -> None:
    """Give the slots back, each only to the window it was taken in."""
    for bucket, window in slots:
        limiter.release(bucket, window)


async def _learning_link(db: AsyncSession, device: Device, body: KioskLearningLinkIn,
                         ) -> KioskLearningLinkOut:
    person = await _timeclock_person(db, body.person_id)
    slots = _reserve(learning_link_limiter, (_device_bucket(device),))
    sent = False
    try:
        zone = await timeclock.site_zone(db, device.site_id, body.tz)
        sent = await learning_timeclock.send_link(
            db, person.id, device.current_initiative_id, device.site_id,
            datetime.now(zone).date())
        await db.commit()
    finally:
        if not sent:              # only an email sent counts toward the cap
            _release(learning_link_limiter, slots)
    return KioskLearningLinkOut(sent=sent)


async def _learning_override(
    db: AsyncSession, request: Request, device: Device, body: KioskLearningOverrideIn, *,
    via: str, operator_id: uuid.UUID | None = None,
) -> KioskLearningOverrideOut:
    """422 `reason_text_required` (checked before the credentials, so a bad
    form is never a lockout strike); 429 `rate_limited` over the guess cap
    (a slot is reserved before them too); then 403 for every refusal of the admin:
    `override_credentials_invalid` (wrong email or password, a disabled or
    locked account, all alike), `totp_required` (2FA on, no code),
    `totp_invalid`, `totp_enroll_required`, `override_rank`; 409
    `totp_seed_unreadable` is the server's own fault. Never 401: a station
    401 means a revoked key to the laptop edge, and an ended session to
    the kiosk app. A refusal commits first so the lockout count and its
    audit stick."""
    person = await _timeclock_person(db, body.person_id)
    reason_text = (body.reason_text or "").strip() or None
    if body.reason == "other" and reason_text is None:
        raise _err(422, "reason_text_required")
    slots = _reserve(override_limiter, (_device_bucket(device), rate_limit_ip(request)))
    ip = client_ip(request)
    guessed = False
    try:
        admin = await learning_timeclock.verify_admin(
            db, email=body.admin_email, password=body.admin_password,
            totp_code=body.totp_code, serial=device.serial, ip=ip)
    except learning_timeclock.OverrideRefused as exc:
        guessed = exc.code in _GUESS_CODES
        await db.commit()
        status = 409 if exc.code == "totp_seed_unreadable" else 403
        raise _err(status, exc.code) from None
    finally:
        if not guessed:           # only a refused guess keeps its slot
            _release(override_limiter, slots)
    zone = await timeclock.site_zone(db, device.site_id, body.tz)
    row = await learning_timeclock.create_override(
        db, person_id=person.id, admin_id=admin.person_id, device=device,
        reason=body.reason, reason_text=reason_text, scope=body.scope,
        today=datetime.now(zone).date(), via=via, operator_id=operator_id, ip=ip)
    await db.commit()
    return KioskLearningOverrideOut(override_id=row.id)


@learning_router.post("/station/timeclock/learning-link", response_model=KioskLearningLinkOut)
async def station_learning_link(
    body: KioskLearningLinkIn, request: Request, db: DbSession,
) -> KioskLearningLinkOut:
    """"Email me the link" at a Time Clock station: a fresh one-click link
    for the station's move (the general set without one). `sent` is false
    when the station would not warn this person (nothing outstanding, or a
    "day" override today), they have no usable address, or one already
    went out this minute. 429 `rate_limited` over the per-kiosk cap."""
    device = await _timeclock_station(request, db, body.serial)
    await enforce_read_only_config(db, request)
    return await _learning_link(db, device, body)


@learning_router.post("/station/timeclock/learning-override", response_model=KioskLearningOverrideOut)
async def station_learning_override(
    body: KioskLearningOverrideIn, request: Request, db: DbSession,
) -> KioskLearningOverrideOut:
    """An admin lets a worker with unsigned learning punch at a Time Clock
    station (see `_learning_override`). Read-only mode refuses it with
    423, as it does the punch."""
    device = await _timeclock_station(request, db, body.serial)
    await enforce_read_only_config(db, request)
    return await _learning_override(db, request, device, body, via="station_key")


@learning_router.post("/timeclock/learning-link", response_model=KioskLearningLinkOut)
async def timeclock_learning_link(
    body: KioskLearningLinkIn, db: DbSession,
    actor: AuthContext = require_permission("kiosk", "view"),
) -> KioskLearningLinkOut:
    """Session twin of the station's learning-link, on the kiosk's move."""
    device = await _kiosk_device(db, body.serial)
    _require_move(actor, device.current_initiative_id)
    return await _learning_link(db, device, body)


@learning_router.post("/timeclock/learning-override", response_model=KioskLearningOverrideOut)
async def timeclock_learning_override(
    body: KioskLearningOverrideIn, request: Request, db: DbSession,
    actor: AuthContext = require_permission("kiosk", "view"),
) -> KioskLearningOverrideOut:
    """Session twin of the station's learning-override, on the kiosk's
    move. The admin types their own credentials; the signed-in operator
    is recorded beside them."""
    device = await _kiosk_device(db, body.serial)
    _require_move(actor, device.current_initiative_id)
    return await _learning_override(db, request, device, body, via="session",
                                    operator_id=actor.person.id)


# ── printer maintenance (kiosk:view) ─────────────────────────────────

@router.post("/printer-events", status_code=204)
async def record_printer_event(
    body: KioskPrinterEventIn, request: Request, db: DbSession,
    actor: AuthContext = require_permission("kiosk", "view"),
) -> None:
    """Record printer maintenance a kiosk performed over WebUSB. The work
    itself is browser-to-printer and never touches the server, so this
    endpoint exists purely to leave a trail: one audit_log row against
    the kiosk's Device, which surfaces on the portal's /audit page and in
    the actor's own /auth/me/activity.

    `event` is an enum so later printer maintenance — a head cleaning, a
    firmware push — becomes another member rather than another endpoint;
    `factory_reset` is its only member today.

    Failures are recorded as well as successes: a reset that left a
    printer stuck halfway is exactly what an admin wants to find later,
    so `outcome="failed"` carries the step it died on and the message the
    operator saw. Null-valued fields are left out of `changes` rather
    than stored as nulls, so the audit viewer's change table shows only
    what actually happened.

    Read-only mode does NOT block this (see READ_ONLY_EXEMPT_PATHS): the
    physical reset already happened, and refusing to record it during a
    maintenance freeze loses the trail this endpoint exists to create.
    Nothing here but an append-only audit row is written, which is safe
    while frozen — a deliberate difference from /kiosk/scans and
    /kiosk/timeclock/*, whose writes are real data the kiosk can retry.
    """
    device = await _kiosk_device(db, body.serial)
    changes = {"outcome": body.outcome,
               "printer_model": body.printer_model,
               "printer_firmware": body.printer_firmware,
               "calibrated": body.calibrated,
               "failed_step": body.failed_step,
               "error": body.error}
    # last_seen_at only: the kiosk's configuration did not change.
    device.last_seen_at = datetime.now(UTC)
    audit(db, actor_id=actor.person.id, entity_type="device",
          entity_id=str(device.id), action=f"kiosk_printer_{body.event}",
          changes={k: v for k, v in changes.items() if v is not None},
          ip=client_ip(request))
    await db.commit()


# ── label vocabulary (kiosk:view) ────────────────────────────────────

@router.get("/labels/vocab", response_model=list[LabelVocabOut])
async def list_label_vocab(
    db: DbSession, kind: str | None = None,
    _actor: AuthContext = require_permission("kiosk", "view"),
) -> list[LabelVocabOut]:
    """The label vocabulary (types, sizes, DPI, languages) for the kiosk.

    Why a second route instead of reusing GET /labels/vocab: that one
    gates on labels:view, which the `worker` role does not hold —
    kiosk:view does not imply it. Without this a worker standing at a
    kiosk could not pick a label size or DPI for a test label on
    /labels/printers.

    Read-only reference data: the same rows, the same ordering, and the
    same template usage counts as the portal's listing (it reuses
    `labels.vocab_usage`), so the two payloads are identical. Nothing
    here is writable from the kiosk — vocab edits stay devtools-gated in
    the portal.
    """
    q = select(LabelVocab).order_by(natural(LabelVocab.kind), LabelVocab.sort_order,
                                    natural(LabelVocab.key))
    if kind is not None:
        q = q.where(LabelVocab.kind == kind)
    rows = (await db.execute(q)).scalars().all()
    usage = await _vocab_usage(db)
    out = []
    for r in rows:
        item = LabelVocabOut.model_validate(r)
        item.usage_count = usage.get((r.kind, r.key), 0)
        out.append(item)
    return out


@router.get("/labels/bundle", response_model=GeneratedLabelBundleOut)
async def get_kiosk_label_bundle(
    db: DbSession, initiative_id: uuid.UUID, label_type: str,
    actor: AuthContext = require_permission("labels", "view"),
) -> GeneratedLabelBundleOut:
    """Bulk Print's data source: the same bundle as the portal's
    GET /labels/generated/bundle, under /kiosk because a kiosk session can
    reach only /kiosk/* (and the sign-in lifecycle).

    Needs labels:view (the dependency) and kiosk:view (the kiosk router has
    no router-level guard, so each route carries its own). A move-password
    session is locked to its move. An unknown label type is a 422 here,
    where the portal route answers with an empty bundle.
    """
    ensure_kiosk_data_allowed(actor)  # kiosk:view, no client group limits
    _require_move(actor, initiative_id)
    ini = await _scoped_initiative(db, actor, initiative_id)
    known = await db.get(LabelVocab, ("type", label_type))
    if known is None:
        raise _err(422, "unknown_label_type")
    return await generated_label_bundle(db, ini, label_type)


# ── kiosk sounds (kiosk:view or station key) ─────────────────────────

KIOSK_SOUND_MAX_BYTES = 2 * 1024 * 1024   # matches the kiosk's MAX_SOUND_BYTES


async def _kiosk_caller(request: Request, db: AsyncSession,
                        serial: str | None) -> tuple[AuthContext | None, Device | None]:
    """Who is calling a kiosk-sound route: a person session with kiosk:view
    (`Authorization: Bearer ...`), or an RFID or Dock Station's key
    (`Authorization: Station <key>`) for the kiosk `serial` (a Label
    Station's key is 403 not_rfid_station). Returns
    (actor, None) or (None, device). The session path runs the same checks
    as every other route (kiosk session scope, forced password change,
    read-only); the station path runs the station-key check and the
    read-only check without a person, like /kiosk/station/*."""
    scheme, _, raw = (request.headers.get("authorization") or "").partition(" ")
    raw = raw.strip()
    if scheme == "Station":
        if not serial:
            raise HTTPException(status_code=401, detail={"code": "station_key_invalid"},
                                headers={"WWW-Authenticate": "Bearer"})
        device = await station_device(request, db, serial)
        if device.station_type not in station_keys.READER_STATION_TYPES:
            # sounds feed the RFID or Dock Station's alarm: a Label Station's key is refused
            raise _err(403, "not_rfid_station")
        await enforce_read_only_config(db, request)
        return None, device
    if scheme.lower() != "bearer" or not raw:
        raise HTTPException(status_code=401, detail={"code": "missing_token"},
                            headers={"WWW-Authenticate": "Bearer"})
    user = await authenticate_request(db, request, raw)
    if not user.access.can("kiosk", "view"):
        raise HTTPException(status_code=403, detail={"code": "forbidden"})
    return user, None


# the multipart body around a 2 MB file: boundaries, part headers, serial
KIOSK_SOUND_MAX_BODY = KIOSK_SOUND_MAX_BYTES + 64 * 1024


async def sound_upload_file(request: Request) -> tuple[FormData, StarletteUploadFile]:
    """The `file` part of a sound upload, parsed only after the caller is
    authenticated (callers check auth first). Starlette spools the whole
    multipart body to disk before any size check can run, so the declared
    length is checked up front: none (a chunked body) is 411
    length_required, over KIOSK_SOUND_MAX_BODY is 413 file_too_large. The
    parse itself allows one file and small fields. Shared by the kiosk and
    portal upload routes; the caller closes the returned form."""
    if not request.headers.get("content-type", "").startswith("multipart/"):
        raise _err(422, "multipart_required")
    declared = request.headers.get("content-length")
    if declared is None or not (declared.isascii() and declared.isdigit()):
        raise _err(411, "length_required")
    if int(declared) > KIOSK_SOUND_MAX_BODY:
        raise _err(413, "file_too_large", max_bytes=KIOSK_SOUND_MAX_BYTES)
    try:
        form = await request.form(max_files=1, max_fields=4, max_part_size=4096)
    except StarletteHTTPException:
        # Starlette's own limits (a second file, too many or too big fields)
        # or a body that isn't valid multipart
        raise _err(422, "bad_upload") from None
    file = form.get("file")
    if not isinstance(file, StarletteUploadFile):
        await form.close()
        raise _err(422, "file_required")
    return form, file


async def save_kiosk_sound(db: AsyncSession, file: StarletteUploadFile, *,
                           actor_id: uuid.UUID | None, device: Device | None,
                           via: str) -> KioskSound:
    """Validate and store one uploaded kiosk sound: audio only (`audio/*`),
    2 MB max, in Spaces under `kiosk-sounds/<uuid>`, with its kiosk_sounds
    row and an audit row. Shared by the kiosk upload and the portal's
    /kiosk-sounds upload. The caller commits."""
    content_type = (file.content_type or "").split(";")[0].strip().lower()
    if not content_type.startswith("audio/") or len(content_type) > 100:
        raise _err(422, "not_audio")
    data = await file.read(KIOSK_SOUND_MAX_BYTES + 1)
    if len(data) == 0:
        raise _err(422, "empty_file")
    if len(data) > KIOSK_SOUND_MAX_BYTES:
        raise _err(413, "file_too_large", max_bytes=KIOSK_SOUND_MAX_BYTES)
    name = (file.filename or "").strip()[:200] or "sound"
    key = f"kiosk-sounds/{uuid.uuid4()}"
    await put_object(key, data, content_type)
    sound = KioskSound(name=name, content_type=content_type, size=len(data),
                       storage_key=key, uploaded_by=actor_id,
                       uploaded_from_device=device.id if device else None)
    db.add(sound)
    await db.flush()
    audit(db, actor_id=actor_id, entity_type="kiosk_sound",
          entity_id=str(sound.id), action="create",
          changes={"name": name, "content_type": content_type, "size": len(data),
                   "device_id": str(device.id) if device else None, "via": via})
    return sound


async def kiosk_sound_response(sound: KioskSound) -> Response:
    """The sound's bytes as an `audio/*` response with nosniff; 404
    `sound_not_found` when the storage object is gone."""
    try:
        data = await get_object(sound.storage_key)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
            raise _err(404, "sound_not_found") from None
        raise
    return Response(content=data, media_type=sound.content_type,
                    headers={"X-Content-Type-Options": "nosniff",
                             "Cache-Control": "private, max-age=86400"})


async def delete_kiosk_sound_object(key: str) -> None:
    await delete_object(key)


@router.post("/sounds", response_model=KioskSoundOut, status_code=201)
async def upload_kiosk_sound(
    request: Request, db: DbSession,
    serial: Annotated[str | None, Query(max_length=120)] = None,
) -> KioskSoundOut:
    """Upload a sound a kiosk config can name by its portal id. Audio only
    (`audio/*`), 2 MB max. Stored in Spaces under `kiosk-sounds/<uuid>`.
    Multipart: `file` (required) and `serial` (optional with a session:
    records which kiosk sent it). A station key names its kiosk in the
    query string (`?serial=`), so the caller is authenticated before the
    body is parsed (see sound_upload_file)."""
    actor, station = await _kiosk_caller(request, db, serial)
    form, file = await sound_upload_file(request)
    try:
        device = station
        form_serial = form.get("serial")
        if form_serial is not None and (not isinstance(form_serial, str)
                                        or len(form_serial) > 120):
            raise _err(422, "bad_serial")
        named = (form_serial or serial or "").strip()
        if device is None and named:
            device = await db.scalar(select(Device).where(
                Device.serial == named, Device.device_type == "kiosk"))
        sound = await save_kiosk_sound(
            db, file, actor_id=actor.person.id if actor else None, device=device,
            via="station_key" if station else "session")
        await db.commit()
    finally:
        await form.close()
    return KioskSoundOut(id=sound.id, name=sound.name,
                         content_type=sound.content_type, size=sound.size)


@router.get("/sounds/{sound_id}")
async def download_kiosk_sound(
    sound_id: uuid.UUID, request: Request, db: DbSession,
    serial: Annotated[str | None, Query(max_length=120)] = None,
) -> Response:
    """The sound's bytes, streamed by the API (no presigned URL, so a
    browser kiosk needs no bucket CORS). The Content-Type is the stored
    `audio/*` type, with nosniff so it can never be read as anything else.
    404 `sound_not_found` for an unknown id."""
    await _kiosk_caller(request, db, serial)
    sound = await db.get(KioskSound, sound_id)
    if sound is None:
        raise _err(404, "sound_not_found")
    return await kiosk_sound_response(sound)
