"""API response/request models (Pydantic)."""

import json
import re
import urllib.parse
import uuid
from datetime import date, datetime
from ipaddress import IPv4Address
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    EmailStr,
    Field,
    SerializerFunctionWrapHandler,
    StringConstraints,
    field_validator,
    model_serializer,
    model_validator,
)

from serversherpa.imports.job_options import without_worker_keys
from serversherpa.imports.parsing import CANONICAL
from serversherpa.learning import languages as learning_languages
from serversherpa.notifications.kinds import CATEGORY_KEYS, category_on
from serversherpa.notifications.schedule import DAYS

if TYPE_CHECKING:
    from serversherpa.notifications.watches import WatchView


def _lower(v: str) -> str:
    return v.lower()


# Vocabulary colours are free-picked and land in a CSS custom property, so the
# format is checked — the status-values spec skipped this when colour was a
# token from a fixed <select>. Case-insensitive in, lowercase out, so equality
# and diffing are stable.
HexColor = Annotated[
    str,
    Field(pattern=r"^#[0-9a-fA-F]{6}$"),
    AfterValidator(_lower),
]


class PersonOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    first_name: str
    last_name: str
    preferred_name: str | None
    display_name: str
    email: str | None
    job_title: str | None
    avatar_key: str | None
    avatar_url: str | None = None  # presigned; set by routes via with_avatar()


# The categories a person sets their own switches for: all but account
# security, which is always on (notifications/kinds.py CATEGORIES).
_SWITCH_CATEGORIES: tuple[str, ...] = tuple(k for k in CATEGORY_KEYS if k != "security")

# "HH:MM", or "HH:MM:SS" whose seconds are dropped
_CLOCK = re.compile(r"(?P<hm>(?:[01]\d|2[0-3]):[0-5]\d)(?::[0-5]\d)?")


class SwitchOverride(BaseModel):
    """A person's own Inbox, Email and Push values for one category. A value left
    None follows the company default, and is left out of what is stored and
    returned: the saved blob holds only what the person chose."""

    model_config = ConfigDict(extra="ignore")

    inbox: bool | None = None
    email: bool | None = None
    push: bool | None = None

    @model_serializer(mode="wrap")
    def _only_own_values(self, handler: SerializerFunctionWrapHandler):
        return {k: v for k, v in handler(self).items() if v is not None}


class NotifSchedule(BaseModel):
    """When email may reach the person: their timezone (None: the company
    reference zone), the days they work, and quiet hours as two local "HH:MM"
    times, both or neither and different (the window may run past midnight).
    A rejected value's message is its code: invalid_days or invalid_quiet_hours.

    The timezone is any string here: the model never loads it, so a stored zone
    that later stops loading cannot break reading preferences (login, /auth/me),
    and schedule_from_prefs() falls back to the reference zone when it is used.
    Saving is where the zone is checked (PUT /auth/me/preferences answers 422
    invalid_timezone). Days and quiet hours cannot go stale after a valid save,
    so the model checks those."""

    model_config = ConfigDict(extra="ignore")

    timezone: str | None = None
    days: list[str] = Field(default_factory=lambda: list(DAYS))
    quiet_start: str | None = None
    quiet_end: str | None = None

    @field_validator("days")
    @classmethod
    def _days_are_known_and_unique(cls, v: list[str]) -> list[str]:
        """At least one day, none unknown or repeated; in week order."""
        if not v or len(set(v)) != len(v) or not set(v) <= set(DAYS):
            raise ValueError("invalid_days")
        return [d for d in DAYS if d in v]

    @field_validator("quiet_start", "quiet_end")
    @classmethod
    def _clock_time(cls, v: str | None) -> str | None:
        if v is None:
            return None
        match = _CLOCK.fullmatch(v)
        if match is None:
            raise ValueError("invalid_quiet_hours")
        return match["hm"]

    @model_validator(mode="after")
    def _quiet_hours_are_a_window(self) -> "NotifSchedule":
        if (self.quiet_start is None) != (self.quiet_end is None):
            raise ValueError("invalid_quiet_hours")
        if self.quiet_start is not None and self.quiet_start == self.quiet_end:
            raise ValueError("invalid_quiet_hours")
        return self


class NotifPrefs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    # in-app sound played when a new inbox item arrives while the portal is open
    sound: Literal["none", "chime", "ping", "pop", "bell"] = "chime"
    # The person's own Inbox, Email and Push values per category (notifications/kinds.py
    # CATEGORIES): only what they changed. A category with no entry, or a value left
    # unset, follows the company default (notifications/company.py). Account security
    # is always on, so it is never stored.
    switches: dict[str, SwitchOverride] = Field(default_factory=dict)
    # When email may reach them: timezone, working days, quiet hours.
    schedule: NotifSchedule = Field(default_factory=NotifSchedule)

    @field_validator("switches")
    @classmethod
    def _own_values_of_known_categories(
            cls, v: dict[str, SwitchOverride]) -> dict[str, SwitchOverride]:
        """Drop unknown categories, account security, a category that is off
        (Learning while Learning is off: checked now, not at import) and entries
        that hold no value; the rest in the registry's order."""
        return {k: v[k] for k in _SWITCH_CATEGORIES
                if k in v and category_on(k)
                and (v[k].inbox is not None or v[k].email is not None
                     or v[k].push is not None)}


NAMED_ACCENTS = {"amber", "aqua", "blue", "violet", "pink", "green"}


class UiPreferences(BaseModel):
    """Per-account UI preferences, stored in user_accounts.ui_prefs (JSONB).
    Unknown keys are dropped on read, so retired options age out safely."""

    model_config = ConfigDict(extra="ignore")

    accent: str = "amber"  # a named accent or a custom #rrggbb color
    theme: Literal["light", "dark"] = "light"
    density: Literal["comfortable", "compact"] = "comfortable"
    list_size: Literal["small", "default", "large", "xlarge"] = "default"
    motion: bool = True
    notif: NotifPrefs = NotifPrefs()
    # Per-page list UI state (visible columns, sort, column filters), keyed
    # by page — free-form so the portal can evolve the shape without an API
    # change. Same PUT endpoint as every other preference; the portal is
    # responsible for merging so one page's save never clobbers another's.
    list_prefs: dict = {}
    nav_mode: Literal["expanded", "rail", "hidden"] = "expanded"
    nav_bg: str = "default"      # "default" or a custom #rrggbb color
    nav_size: Literal["small", "default", "large", "xlarge"] = "default"
    # How collapsible lists start: always open, always closed, or each
    # list's last state (kept in list_prefs["open_state"]).
    list_view: Literal["expanded", "collapsed", "last"] = "expanded"

    @field_validator("accent")
    @classmethod
    def _accent_named_or_hex(cls, v: str) -> str:
        if v in NAMED_ACCENTS or re.fullmatch(r"#[0-9a-fA-F]{6}", v):
            return v
        raise ValueError("accent must be a named accent or #rrggbb")

    @field_validator("nav_bg")
    @classmethod
    def _nav_bg_default_or_hex(cls, v: str) -> str:
        if v == "default" or re.fullmatch(r"#[0-9a-fA-F]{6}", v):
            return v
        raise ValueError("nav_bg must be 'default' or #rrggbb")


class LoginIn(BaseModel):
    email: EmailStr
    password: str
    # "kiosk" adds the kiosk:view gate before a session is minted (the
    # kiosk app sends it; the portal never does).
    client: Literal["portal", "kiosk"] = "portal"


class PasswordResetRequestIn(BaseModel):
    # a plain str, not EmailStr: a malformed address must get the same 202
    # as everything else, never a 422 that reveals validation
    email: str = Field(max_length=320)


class PasswordResetCheckIn(BaseModel):
    token: str


class PasswordResetConfirmIn(BaseModel):
    token: str
    new_password: str = Field(max_length=1024)


class PasswordResetCheckOut(BaseModel):
    valid: bool
    # the token's account has never had a password (an invite, or a reset
    # requested before the invite was used): the page says "Set your password"
    first_password: bool = False


class ScopeOut(BaseModel):
    global_: bool = Field(alias="global")
    client_ids: list[uuid.UUID] = []
    partner_ids: list[uuid.UUID] = []
    # clients where this login sees only some client groups' assets
    restricted_client_ids: list[uuid.UUID] = []
    model_config = ConfigDict(populate_by_name=True)


class TotpStatusOut(BaseModel):
    enrolled: bool
    enrolled_at: datetime | None
    required: bool                # by user flag, group, role or site policy
    backup_codes_remaining: int


class KioskMoveOut(BaseModel):
    """The move a kiosk session is locked to (a move-password sign-in)."""

    initiative_id: uuid.UUID
    name: str


class MoveLoginIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class SessionOut(BaseModel):
    status: Literal["ok"] = "ok"
    access_token: str
    token_type: str = "bearer"
    expires_in: int              # access-token TTL, seconds
    session_expires_at: datetime  # absolute end of the login (24h rule)
    person: PersonOut
    roles: list[str]
    must_change_password: bool
    must_change_reason: Literal["temporary", "expired"] | None = None
    password_expires_at: datetime | None = None
    preferences: UiPreferences
    perms: dict[str, dict[str, bool]]
    max_rank: int
    scope: ScopeOut
    password_min_length: int = 8
    totp: TotpStatusOut
    kiosk_move: KioskMoveOut | None = None


class SessionTemplateOut(BaseModel):
    """A SessionOut without its tokens — what the laptop edge needs to mint
    its own offline session for a move's kiosk identity."""

    person: PersonOut
    roles: list[str]
    must_change_password: bool
    must_change_reason: Literal["temporary", "expired"] | None = None
    password_expires_at: datetime | None = None
    preferences: UiPreferences
    perms: dict[str, dict[str, bool]]
    max_rank: int
    scope: ScopeOut
    password_min_length: int = 8
    totp: TotpStatusOut
    kiosk_move: KioskMoveOut | None = None


class KioskEdgeMovePassword(BaseModel):
    initiative_id: uuid.UUID
    name: str
    argon2_hash: str
    session: SessionTemplateOut
    # changes whenever the move's password changes; the edge sends it back
    # as `have=` so an unchanged password costs no hashing and no audit row
    version: str


class KioskEdgeMovePasswordsOut(BaseModel):
    moves: list[KioskEdgeMovePassword]
    unchanged: bool = False


class LoginChallengeOut(BaseModel):
    """Password accepted; the second factor is still owed. No session or
    cookie exists yet — only the 2FA endpoints accept the token."""

    status: Literal["totp_verify", "totp_enroll"]
    challenge_token: str
    backup_codes_remaining: int | None = None


class MeOut(BaseModel):
    person: PersonOut
    roles: list[str]
    session_expires_at: datetime
    must_change_password: bool
    must_change_reason: Literal["temporary", "expired"] | None = None
    password_expires_at: datetime | None = None
    preferences: UiPreferences
    perms: dict[str, dict[str, bool]]
    max_rank: int
    scope: ScopeOut
    password_min_length: int = 8
    totp: TotpStatusOut
    kiosk_move: KioskMoveOut | None = None


class TotpVerifyIn(BaseModel):
    code: str = Field(min_length=6, max_length=16)
    remember: bool = False


class TotpEnrollStartOut(BaseModel):
    secret: str
    otpauth_uri: str


class TotpEnrollConfirmIn(BaseModel):
    code: str = Field(min_length=6, max_length=8)
    remember: bool = False


class BackupCodesOut(BaseModel):
    backup_codes: list[str]


class TotpEnrollConfirmOut(BackupCodesOut):
    session: SessionOut | None = None   # set only on the forced-at-login path


class TotpRegenerateIn(BaseModel):
    # A formatted backup code is 11 chars ("XXXXX-XXXXX"); verify_code
    # accepts backup codes here too, so the field must fit one.
    code: str = Field(min_length=6, max_length=16)


class ErrorOut(BaseModel):
    code: str


# ── kiosk: pairing + heartbeat ─────────────────────────────────────

from serversherpa.services.kiosk_pairing import PairStatus  # noqa: E402


class PairCreateIn(BaseModel):
    serial: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=80)

    @field_validator("serial", "name")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("blank")
        return v


class PairCreateOut(BaseModel):
    code: str
    poll_token: str          # returned exactly once; only its hash is stored
    link_url: str
    expires_at: datetime


class PairPollIn(BaseModel):
    poll_token: str = Field(min_length=1, max_length=200)


class PairPollOut(BaseModel):
    status: PairStatus
    session: SessionOut | None = None   # present only when status == "approved"


class PairInfoOut(BaseModel):
    code: str
    kiosk_name: str
    serial: str
    status: PairStatus
    expires_at: datetime


KIOSK_CONFIG_MAX_BYTES = 64 * 1024


def _kiosk_config_bounded(v: dict[str, Any] | None) -> dict[str, Any] | None:
    """A kiosk config document is at most 64 KB of JSON."""
    if v is not None and len(json.dumps(v).encode()) > KIOSK_CONFIG_MAX_BYTES:
        raise ValueError("config too large")
    return v


class KioskConfigReplyMixin(BaseModel):
    """Config + clock + scan type fields on both check-in replies.
    `config` is the whole document only when the kiosk is behind
    (`config_applied_version` missing or below `config_version`)."""

    server_time: datetime
    config_version: int = 0
    config: dict[str, Any] | None = None
    scan_status: str | None = None
    scan_status_label: str | None = None


class HeartbeatIn(BaseModel):
    serial: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=80)
    mode: Literal["web", "laptop", "pi", "android", "ios"]
    version: str | None = Field(default=None, max_length=40)
    raw_info: dict[str, Any] = Field(default_factory=dict)
    sign_in: bool = False
    login_method: Literal["password", "link", "biometric"] | None = None
    # Clear Setup acknowledgment: the request id this kiosk has just applied.
    setup_cleared: uuid.UUID | None = None
    # Accepted and ignored, so older edges that still attach the RFID
    # Station's reader snapshot don't get a 422. Reader telemetry arrives
    # only on POST /kiosk/station/heartbeat (station key).
    reader: dict[str, Any] | None = None
    # Kiosk settings sync (spec 2026-10-17): the kiosk's whole config
    # document, when it last changed (portal-corrected kiosk time; null for
    # an unstamped first report), and the portal config version it applied.
    config: dict[str, Any] | None = None
    config_changed_at: datetime | None = None
    config_applied_version: int | None = Field(default=None, ge=0)

    @field_validator("config")
    @classmethod
    def _config_bounded(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        return _kiosk_config_bounded(v)

    @field_validator("serial", "name")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("blank")
        return v

    @field_validator("raw_info")
    @classmethod
    def _raw_info_bounded(cls, v: dict[str, Any]) -> dict[str, Any]:
        if len(v) > 32 or len(json.dumps(v)) > 4096:
            raise ValueError("raw_info too large")
        return v


class HeartbeatOut(KioskConfigReplyMixin):
    device_id: uuid.UUID
    name: str
    registration: Literal["ok", "soon", "expired", "none"]
    token_expires_at: datetime | None
    client_ip: str | None = None  # the caller's public address as the API sees it
    # Clear Setup: the pending request id, repeated until acknowledged,
    # cleared by the kiosk, or cancelled.
    clear_setup: uuid.UUID | None = None


class KioskSignOutIn(BaseModel):
    serial: str = Field(min_length=1, max_length=120)


# ── kiosk biometric sign-in (spec 2026-10-23) ───────────────────────

class BiometricSerialIn(BaseModel):
    """enroll-challenge and challenge: the kiosk's serial."""

    serial: str = Field(min_length=1, max_length=120)


class BiometricEnrollChallengeOut(BaseModel):
    # A signed token (typ "bioenroll", 5 minutes). The app passes the SHA-256
    # of its UTF-8 bytes to KeyGenParameterSpec.setAttestationChallenge.
    nonce: str


# Where a biometric key lives: Android's TEE or StrongBox, or the iOS Secure
# Enclave. An iOS key enrolled without App Attest is "unattested" (App Attest
# is off until SS-521; that follow-up finds and revokes these).
SecurityLevel = Literal["tee", "strongbox", "secure_enclave", "unattested"]

_IOS_ENROLL_FIELDS = ("public_key", "app_attest_key_id", "attestation", "signature")
_IOS_REQUIRED_FIELDS = ("public_key", "signature")


class BiometricEnrollIn(BaseModel):
    """Android sends `chain`; iOS sends `platform: "ios"`, `public_key` and
    `signature`, and `app_attest_key_id` with `attestation` together or not
    at all. A body that mixes or omits a platform's fields is a 422."""

    serial: str = Field(min_length=1, max_length=120)
    nonce: str = Field(min_length=1, max_length=2048)
    platform: Literal["android", "ios"] = "android"
    # Android: KeyStore.getCertificateChain, leaf first, each certificate's
    # DER in standard base64
    chain: list[str] | None = Field(default=None, min_length=1, max_length=10)
    # iOS, each in standard base64: the Secure Enclave key's X9.63 point
    # (04 || X || Y, 65 bytes), the App Attest key id (32 bytes), the App
    # Attest attestation object (CBOR), and the Secure Enclave key's DER
    # ECDSA signature over the nonce's UTF-8 bytes. The two App Attest
    # fields are absent while the app has App Attest off (SS-521).
    public_key: str | None = Field(default=None, max_length=128)
    app_attest_key_id: str | None = Field(default=None, max_length=64)
    attestation: str | None = Field(default=None, max_length=32_768)
    signature: str | None = Field(default=None, max_length=512)

    @field_validator("chain")
    @classmethod
    def _bounded(cls, v: list[str] | None) -> list[str] | None:
        if v is not None and any(len(c) > 16_384 for c in v):
            raise ValueError("certificate too large")
        return v

    @model_validator(mode="after")
    def _platform_fields(self) -> "BiometricEnrollIn":
        given = [name for name in _IOS_ENROLL_FIELDS if getattr(self, name) is not None]
        if self.platform == "android":
            if self.chain is None:
                raise ValueError("an Android enroll needs chain")
            if given:
                raise ValueError(f"an Android enroll takes no {', '.join(given)}")
        else:
            if self.chain is not None:
                raise ValueError("an iOS enroll takes no chain")
            missing = [name for name in _IOS_REQUIRED_FIELDS if name not in given]
            if missing:
                raise ValueError(f"an iOS enroll needs {', '.join(missing)}")
            if (self.app_attest_key_id is None) != (self.attestation is None):
                raise ValueError("an iOS enroll sends app_attest_key_id and attestation "
                                 "together or not at all")
        return self


class BiometricEnrollOut(BaseModel):
    key_id: uuid.UUID
    security_level: SecurityLevel
    renews_at: datetime          # 30 days after the password sign-in


class BiometricChallengeOut(BaseModel):
    key_id: uuid.UUID
    challenge: str               # sign its UTF-8 bytes with SHA256withECDSA
    display_name: str
    photo_url: str | None = None
    expired: bool                # past 30 days: sign in with the password


class BiometricSignInIn(BaseModel):
    key_id: uuid.UUID
    challenge: str = Field(min_length=1, max_length=2048)
    signature: str = Field(min_length=1, max_length=512)   # base64 DER ECDSA


class PersonDetail(BaseModel):
    """Full person record for the profile page."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    first_name: str
    last_name: str
    preferred_name: str | None
    display_name: str
    email: str | None
    phone: str | None
    job_title: str | None
    address_line1: str | None
    address_line2: str | None
    city: str | None
    region: str | None
    postal_code: str | None
    country: str
    badge_uid: uuid.UUID
    created_at: datetime
    avatar_key: str | None = None
    avatar_url: str | None = None
    # only /auth/me/profile fills this (from the caller's own UserAccount) —
    # person-shaped payloads elsewhere leave it None
    password_updated_at: datetime | None = None


class AuditLogItem(BaseModel):
    """One audit row for the admin log viewer — same shape as
    MyActivityItem but actor-explicit instead of by_me-relative."""

    id: uuid.UUID
    at: datetime
    action: str
    entity_type: str
    entity_id: str | None
    ip: str | None
    actor_id: uuid.UUID | None
    actor_name: str | None
    changes: dict
    entity_name: str | None = None
    entity_summary: dict = {}


class MyActivityItem(BaseModel):
    """One row of the signed-in user's history: something they did, or
    something done to their account (by_me=False, actor_name says who).
    `changes` is the audit row's field diff — sensitive fields were already
    redacted at write time by the audit service."""

    id: uuid.UUID
    at: datetime
    action: str
    entity_type: str
    entity_id: str | None
    ip: str | None
    by_me: bool
    actor_name: str | None
    changes: dict
    entity_name: str | None = None
    entity_summary: dict = {}


class AttachmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    entity_type: str
    entity_id: uuid.UUID
    kind: str
    storage_key: str
    filename: str
    content_type: str
    size_bytes: int
    visibility: str = "everyone"
    created_at: datetime
    url: str | None = None  # presigned


class ProfileUpdateIn(BaseModel):
    """Self-service profile edit. Only provided fields change; explicit
    null clears a nullable field."""

    model_config = ConfigDict(extra="forbid")

    first_name: str | None = Field(None, min_length=1)
    last_name: str | None = Field(None, min_length=1)
    preferred_name: str | None = None
    email: EmailStr | None = None
    phone: str | None = None
    job_title: str | None = None
    address_line1: str | None = None
    address_line2: str | None = None
    city: str | None = None
    region: str | None = None
    postal_code: str | None = None
    country: str | None = Field(None, min_length=2, max_length=2)


class ChangePasswordIn(BaseModel):
    current_password: str
    new_password: str = Field(min_length=1)   # real bar: settings.password_min_length


class ResetPasswordIn(BaseModel):
    temp_password: str = Field(min_length=1)  # real bar: settings.password_min_length
    must_change_password: bool = True


class AccountCreateIn(BaseModel):
    """Create a login account for an EXISTING person (external contacts
    promoted to portal users). Mirrors UserCreateIn's account fields."""

    model_config = ConfigDict(extra="forbid")

    login_email: EmailStr
    # required unless `invite`; ignored when `invite` (the route enforces it)
    temp_password: str | None = Field(None, min_length=1)  # real bar: settings.password_min_length
    must_change_password: bool = True
    # email a one-time set-password link instead of setting a temporary password
    invite: bool = False


class RolesUpdateIn(BaseModel):
    roles: list[str]


class SessionItem(BaseModel):
    """One live login (family) on the active-sessions panel."""

    family_id: uuid.UUID
    started_at: datetime
    last_active_at: datetime
    expires_at: datetime
    ip_address: str | None
    user_agent: str | None
    current: bool


class TrustedBrowserOut(BaseModel):
    """One remembered browser (skips the two-factor code until it expires)."""

    id: uuid.UUID
    user_agent: str | None
    created_at: datetime
    last_used_at: datetime | None
    expires_at: datetime


class MyTrustedBrowserOut(TrustedBrowserOut):
    current: bool


class TrustedBrowsersOut(BaseModel):
    trust_days: int
    browsers: list[TrustedBrowserOut]


class MyTrustedBrowsersOut(BaseModel):
    trust_days: int
    browsers: list[MyTrustedBrowserOut]


class UserItem(BaseModel):
    """A person with a login account — the Users directory row."""

    person_id: uuid.UUID
    first_name: str
    last_name: str
    preferred_name: str | None
    display_name: str
    job_title: str | None
    phone: str | None
    contact_email: str | None      # people.email
    login_email: str | None        # user_accounts.email (None only on create without account)
    roles: list[str]
    status: str                    # active | invited | locked | disabled | no_account
    must_change_password: bool
    last_login_at: datetime | None
    account_created_at: datetime | None
    archived_at: datetime | None
    max_rank: int = 0
    avatar_url: str | None = None


class SearchResult(BaseModel):
    """One global-search hit. `kind` tells the client where it links."""

    kind: str          # 'user' (sites/projects/assets join later)
    id: uuid.UUID
    label: str
    sub: str | None


class SearchOut(BaseModel):
    results: list[SearchResult]


class UserCreateIn(BaseModel):
    """Add-person form: person record + optional login account + role grants."""

    model_config = ConfigDict(extra="forbid")

    first_name: str = Field(min_length=1)
    last_name: str = Field(min_length=1)
    preferred_name: str | None = None
    contact_email: EmailStr | None = None
    phone: str | None = None
    job_title: str | None = None
    roles: list[str] = []
    create_account: bool = True
    login_email: EmailStr | None = None
    # required with create_account unless `invite`; ignored when `invite`
    temp_password: str | None = Field(None, min_length=1)  # real bar: settings.password_min_length
    must_change_password: bool = True
    # with create_account: email a one-time set-password link instead
    invite: bool = False


# ── client groups ──────────────────────────────────────────────────

class ClientGroupOut(BaseModel):
    id: uuid.UUID
    name: str
    aliases: list[str]
    asset_count: int
    people_count: int


class ClientGroupIn(BaseModel):
    name: str
    aliases: list[str] = []


class ClientGroupPatchIn(BaseModel):
    name: str | None = None
    aliases: list[str] | None = None


class GroupReviewValueOut(BaseModel):
    value: str
    value_key: str
    asset_count: int
    move_ids: list[uuid.UUID]
    move_names: list[str]
    dismissed: bool


class GroupMergeIn(BaseModel):
    source_id: uuid.UUID
    dry_run: bool = True


class GroupMergePlanOut(BaseModel):
    aliases_added: list[str]
    rows_moved: int
    people_moved: int
    conflicts: list[str]


class GroupReviewMatchIn(BaseModel):
    value: str
    group_id: uuid.UUID


class GroupReviewDismissIn(BaseModel):
    value: str
    dismissed: bool = True


# ── stakeholders (clients & partners) ──────────────────────────────

ORG_STATUSES = {"prospect", "active", "inactive"}
ORG_TIERS = {"standard", "preferred", "strategic"}


def _normalize_website(v: str | None) -> str | None:
    """Client/partner website: strip; empty -> None; a bare domain gets
    `https://` prepended; then it must parse as an http(s) URL with a
    host, or it's rejected. Blocks a `javascript:`/`data:` URL from ever
    reaching the portal's anchor tags (security-fixes task 7) — the
    portal's safeHref() is the second, independent guard at render time."""
    if v is None:
        return None
    v = v.strip()
    if not v:
        return None
    parsed = urllib.parse.urlsplit(v)
    if not parsed.scheme:
        # no scheme at all (e.g. "example.com") -- assume https and
        # reparse, rather than trusting a scheme-like prefix such as
        # "javascript:" or "data:" that urlsplit already recognized
        v = f"https://{v}"
        parsed = urllib.parse.urlsplit(v)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("invalid_website")
    return v


class ManagerRef(BaseModel):
    id: uuid.UUID
    display_name: str


class OrgItem(BaseModel):
    """A stakeholder organization row (client or partner)."""

    id: uuid.UUID
    name: str
    code: str | None
    partner_types: list[str] = []   # partners only
    status: str
    tier: str | None = None            # clients only; None for partners
    service_region: str | None = None  # partners only; None for clients
    phone: str | None
    website: str | None
    address_line1: str | None
    address_line2: str | None
    city: str | None
    region: str | None
    postal_code: str | None
    country: str
    notes: str | None
    account_manager: ManagerRef | None
    contact_count: int
    logo_url: str | None
    archived_at: datetime | None
    created_at: datetime
    # the caller may edit this one and its contacts, by their role at it
    can_change: bool


class PartnerItem(OrgItem):
    """A partner row: an OrgItem plus the parent/child hierarchy (clients
    don't have one, so their payload stays an OrgItem)."""

    parent_id: uuid.UUID | None = None   # None when unset OR not visible
    parent_name: str | None = None
    child_count: int = 0                 # children visible to the actor


class OrgCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    code: str | None = None
    partner_types: list[str] = []   # partners only; API-validated against
                                     # status_values record_type=partner_type
    status: Literal["prospect", "active", "inactive"] = "active"
    tier: Literal["standard", "preferred", "strategic"] = "standard"   # clients only
    service_region: str | None = None   # partners only; freeform, '' -> NULL
    phone: str | None = None
    website: str | None = None
    address_line1: str | None = None
    address_line2: str | None = None
    city: str | None = None
    region: str | None = None
    postal_code: str | None = None
    country: str | None = Field(None, min_length=2, max_length=2)
    notes: str | None = None
    account_manager_id: uuid.UUID | None = None
    parent_id: uuid.UUID | None = None   # partners only; None clears (PATCH)

    @field_validator("website")
    @classmethod
    def _website_normalized(cls, v: str | None) -> str | None:
        return _normalize_website(v)


class OrgUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(None, min_length=1)
    code: str | None = None
    partner_types: list[str] | None = None   # partners only; API-validated
    status: Literal["prospect", "active", "inactive"] | None = None
    tier: Literal["standard", "preferred", "strategic"] | None = None   # clients only
    service_region: str | None = None   # partners only; freeform, '' -> NULL
    phone: str | None = None
    website: str | None = None
    address_line1: str | None = None
    address_line2: str | None = None
    city: str | None = None
    region: str | None = None
    postal_code: str | None = None
    country: str | None = Field(None, min_length=2, max_length=2)
    notes: str | None = None
    account_manager_id: uuid.UUID | None = None
    parent_id: uuid.UUID | None = None   # partners only; None clears (PATCH)

    @field_validator("website")
    @classmethod
    def _website_normalized(cls, v: str | None) -> str | None:
        return _normalize_website(v)


class ContactItem(BaseModel):
    """A person linked to an organization via a scoped role grant."""

    person_id: uuid.UUID
    display_name: str
    email: str | None
    phone: str | None
    job_title: str | None
    avatar_url: str | None
    has_account: bool
    granted_at: datetime
    tier: Literal["owner", "admin", "viewer", "individual"]
    org_title: str | None = None
    functions: list[str] = []
    group_ids: list[uuid.UUID] = []
    restricted: bool = False


class ContactAddIn(BaseModel):
    person_id: uuid.UUID
    tier: Literal["owner", "admin", "viewer", "individual"] = "viewer"


class ContactUpdateIn(BaseModel):
    """Any subset of {tier, org_title, functions, group_ids}. Rank rules apply only
    when tier is present; org_title=null clears; functions replaces the
    whole tag list (validated/normalized server-side)."""

    model_config = ConfigDict(extra="forbid")

    tier: Literal["owner", "admin", "viewer", "individual"] | None = None
    org_title: str | None = None
    functions: list[str] | None = None
    group_ids: list[uuid.UUID] | None = None


class ClientActivityItem(BaseModel):
    """One processed scan on a client's asset, joined for display."""

    id: uuid.UUID
    scanned_at: datetime
    asset_id: uuid.UUID
    asset_name: str | None
    serial_number: str | None
    status: str | None
    status_label: str | None
    status_color: str  # dashboard dot always renders; null-status uses fallback "#51606f"
    site_name: str | None
    device_id: str


class ClientActivityOut(BaseModel):
    events: list[ClientActivityItem]
    activity_7d: int


class AssetTotalsOut(BaseModel):
    """True asset counts for a move's roster or a client's assets, never
    narrowed by client groups: `total` and a count per status key."""

    total: int
    by_status: dict[str, int]


# ── external directory (client/partner contacts + external role) ──

class ExternalLinkItem(BaseModel):
    kind: Literal["client", "partner"]
    org_id: uuid.UUID
    org_name: str
    tier: Literal["owner", "admin", "viewer", "individual"]
    org_title: str | None
    functions: list[str]


class ExternalPersonItem(BaseModel):
    person_id: uuid.UUID
    display_name: str
    first_name: str
    last_name: str
    email: str | None
    phone: str | None
    avatar_url: str | None
    has_login: bool
    login_status: Literal["none", "active", "invited", "disabled"]
    links: list[ExternalLinkItem]


class ExternalDirectoryOut(BaseModel):
    people: list[ExternalPersonItem]
    function_tags: list[str]


class PersonListItem(BaseModel):
    """Minimal person row for pickers (all people, accounted or not)."""

    person_id: uuid.UUID
    display_name: str
    email: str | None
    job_title: str | None
    avatar_url: str | None
    has_account: bool


# ── workers ────────────────────────────────────────────────────────

from datetime import date as _date  # noqa: E402


class WorkerLevelOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    level: str
    rank: int
    title: str
    description: str
    expected_skills: list[str]
    color: str


class WorkerLevelUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(None, min_length=1)
    description: str | None = None
    expected_skills: list[str] | None = None
    color: HexColor | None = None


class WorkerLevelCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: str = Field(min_length=1, max_length=10)
    title: str = Field(min_length=1)
    description: str = ""
    expected_skills: list[str] = []
    color: HexColor
    # A POSITION, not a rank: names the level to insert after; None = first.
    # Required-but-nullable on purpose — the server computes the rank, so no
    # client-side arithmetic and a stale client list can't produce a wrong one.
    after: str | None


class PartnerRef(BaseModel):
    id: uuid.UUID
    name: str


# ── user detail page (GET /users/{id}) ─────────────────────────────

class PersonRef(BaseModel):
    id: uuid.UUID
    display_name: str


class OrgRefOut(BaseModel):
    kind: str            # "client" | "partner"
    id: uuid.UUID
    name: str


class UserDetailPerson(PersonDetail):
    source: str
    source_ref: str | None
    archived_at: datetime | None


class UserDetailAccount(BaseModel):
    login_email: str | None
    status: str                          # active | invited | locked | disabled
    must_change_password: bool
    last_login_at: datetime | None
    created_at: datetime
    password_updated_at: datetime | None
    totp_enrolled: bool
    totp_enrolled_at: datetime | None
    totp_required: bool                  # the per-user flag only
    totp_effective_required: bool        # user flag OR group OR role OR site policy
    two_factor_enabled: bool             # the site's two-factor master switch


class TotpRequiredIn(BaseModel):
    required: bool


class UserRoleGrant(BaseModel):
    role: str
    label: str
    rank: int
    scope_anchor: str
    org: OrgRefOut | None
    granted_by: PersonRef | None
    granted_at: datetime
    # client grants only, global callers only; [] otherwise
    group_ids: list[uuid.UUID] = []


class UserWorkerCard(BaseModel):
    trade: str | None
    level: str | None
    level_title: str | None
    level_color: str | None
    partner: PartnerRef | None
    status: str
    status_label: str
    status_color: str


class UserNotificationGroup(BaseModel):
    id: uuid.UUID
    name: str
    added_at: datetime


class UserAccessGroupRow(BaseModel):
    id: uuid.UUID
    name: str
    description: str
    gate_count: int
    gated_pages: list[str]
    added_by: PersonRef | None
    added_at: datetime


class UserOverrideRow(BaseModel):
    resource: str
    resource_label: str
    action: str
    allow: bool
    set_by: PersonRef | None
    set_at: datetime


class UserAccessBlock(BaseModel):
    groups: list[UserAccessGroupRow]
    overrides: list[UserOverrideRow]
    scope: dict
    scope_orgs: list[OrgRefOut]
    cells: dict


class UserSessionRow(BaseModel):
    family_id: uuid.UUID
    started_at: datetime
    last_active_at: datetime
    expires_at: datetime
    ip_address: str | None
    user_agent: str | None


class UserDetailOut(BaseModel):
    person: UserDetailPerson
    account: UserDetailAccount
    roles: list[UserRoleGrant]
    max_rank: int
    worker: UserWorkerCard | None
    notification_groups: list[UserNotificationGroup]
    access: UserAccessBlock | None       # None below rank 60 unless viewing yourself
    sessions: list[UserSessionRow] | None  # None without users:change (global)


class AccessGroupsUpdateIn(BaseModel):
    group_ids: list[uuid.UUID]


class AccessGroupsOut(BaseModel):
    group_ids: list[uuid.UUID]


class WorkerItem(BaseModel):
    person_id: uuid.UUID
    display_name: str
    first_name: str
    last_name: str
    contact_email: str | None
    phone: str | None
    avatar_url: str | None
    has_account: bool
    trade: str | None
    level: str | None
    level_color: str | None     # None = unleveled; worker_levels.color otherwise
    status: str                 # any status_values key under record_type='worker'
    status_label: str
    status_color: str
    status_note: str | None
    will_travel: bool | None    # None = not set
    travel_region: str | None
    travel_restrictions: str | None
    partner: PartnerRef | None
    cert_count: int
    certs_expired: int


class WorkerInitiativeItem(BaseModel):
    initiative_id: uuid.UUID
    initiative_name: str
    type_label: str | None
    type_color: str | None
    status_label: str
    status_color: str
    work_type_label: str | None
    work_type_color: str | None
    site_worked_name: str | None
    rating: int | None
    added_at: datetime


class WorkerDetailOut(WorkerItem):
    """WorkerItem + the person-record extras and history the full-detail
    page shows. person_notes is Person.notes (the imported V2 leftovers
    live there) — distinct from the /notes entity rows."""

    preferred_name: str | None
    job_title: str | None
    address_line1: str | None
    address_line2: str | None
    city: str | None
    region: str | None
    postal_code: str | None
    # country and badge_uid are otherwise non-null (Person.country has a
    # server default, badge_uid is generated) — nullable here because
    # get_worker() redacts them to None for non-global (partner-anchored)
    # actors, per security-fixes task 5 finding (a).
    country: str | None
    badge_uid: uuid.UUID | None
    rfid_tag: str | None
    person_notes: str | None
    source: str
    source_ref: str | None
    created_at: datetime
    level_def: WorkerLevelOut | None
    initiatives: list[WorkerInitiativeItem]


class WorkerProfileIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trade: str | None = None
    level: str | None = None
    partner_id: uuid.UUID | None = None
    # Not a Literal: statuses are vocabulary rows in status_values
    # (record_type='worker'), created via /status-values by a developer.
    # Runtime-validated in api/worker_edits.py's apply_profile_update against
    # StatusValue, mirroring how sites validate `status` in _check_lookups.
    status: str | None = None
    status_note: str | None = None
    will_travel: bool | None = None
    travel_region: str | None = None
    travel_restrictions: str | None = None


class CertItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    issuer: str | None
    issued_on: _date | None
    expires_on: _date | None
    # "manual" (added by hand) or "learning" (written by a learning sign-off)
    source: str
    learning_initiative_id: uuid.UUID | None


class CertCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    issuer: str | None = None
    issued_on: _date | None = None
    expires_on: _date | None = None


# ── sites ──────────────────────────────────────────────────────────


class ClientRef(BaseModel):
    client_id: uuid.UUID
    name: str


class SiteItem(BaseModel):
    id: uuid.UUID
    name: str
    code: str | None = None
    site_type: str | None = None
    type_label: str | None = None
    type_color: str | None = None
    status: str
    status_label: str
    status_color: str
    address_line1: str | None = None
    address_line2: str | None = None
    city: str | None = None
    region: str | None = None
    postal_code: str | None = None
    country: str
    latitude: float | None = None
    longitude: float | None = None
    timezone: str | None = None
    dc_provider: str | None = None
    partner_id: uuid.UUID | None = None
    partner_name: str | None = None
    notes: str | None = None
    archived_at: datetime | None = None
    created_at: datetime
    clients: list[ClientRef] = []


class SiteDetail(SiteItem):
    pass


class StatusRecordTypeOut(BaseModel):
    """One entry of the frozen status-record-type registry (status/registry.py)
    — served so the portal's vocabulary editor offers every record type
    without a code change when a deploy adds one."""

    id: str
    label: str
    resource: str
    array: bool


class StatusValueOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    record_type: str
    key: str
    label: str
    description: str
    color: str
    sort_order: int
    is_active: bool
    # 0-100 or null (excluded from the weighted-progress calc)
    progress_weight: int | None = None
    # where an asset status may be picked, per surface (yes / no / dev); the
    # effective dict for every asset row, null for other record types
    availability: dict[str, str] | None = None
    # populated only on the devtools-gated listing — an entity-scoped read
    # has no business paying for the count query
    usage_count: int | None = None

    @model_validator(mode="wrap")
    @classmethod
    def _effective_availability(cls, data, handler):
        """An asset row never reports a raw null: rows nobody has edited
        yet read through the is_active fallback."""
        out = handler(data)
        if getattr(data, "record_type", None) == "asset":
            from serversherpa.status.availability import effective_availability
            out.availability = effective_availability(data)
        return out


class StatusValueCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    record_type: str
    # slug, not prose — this is a stable identifier code may compare against
    key: str = Field(min_length=1, max_length=40, pattern=r"^[a-z0-9_]+$")
    label: str = Field(min_length=1)
    description: str = ""
    color: HexColor
    sort_order: int = 0
    # Any, not `int | None` — an out-of-range OR non-int value must reach the
    # route's manual 0-100 check and come back as the `invalid_progress_weight`
    # code (the routes' _err convention), not pydantic's own type-coercion
    # error shape.
    progress_weight: Any = None
    # Any for the same reason: the route validates it (invalid_availability)
    availability: Any = None


class StatusValueUpdateIn(BaseModel):
    # extra="forbid" is what makes key/record_type immutable — a PATCH naming
    # them is a 422, not a silent no-op
    model_config = ConfigDict(extra="forbid")

    label: str | None = Field(None, min_length=1)
    description: str | None = None
    color: HexColor | None = None
    sort_order: int | None = None
    is_active: bool | None = None
    # see StatusValueCreateIn.progress_weight — Any so validation stays in
    # the route with the shared error code
    progress_weight: Any = None
    availability: Any = None


class SiteLookupOut(BaseModel):
    key: str
    label: str
    description: str
    sort_order: int
    icon: str | None = None
    color: str | None = None
    model_config = ConfigDict(from_attributes=True)


class SiteTypeCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # slug, not prose — this is a stable identifier and an FK target
    key: str = Field(min_length=1, max_length=40, pattern=r"^[a-z0-9_]+$")
    label: str = Field(min_length=1)
    description: str = ""
    sort_order: int = 0
    icon: str | None = None
    color: HexColor


class SiteLookupUpdateIn(BaseModel):
    # Fields mirror update_site_type's mutable set exactly — a field the handler
    # does not write is how you get a silent no-op. `color` was removed in
    # ae198dd when 0012 folded site_statuses into status_values and left this
    # schema's colour vestigial; 0013 gave site_types its own colour column, so
    # it is real again and the handler writes it.
    label: str | None = None
    description: str | None = None
    sort_order: int | None = None
    icon: str | None = None
    color: HexColor | None = None


class SiteClientsIn(BaseModel):
    client_ids: list[uuid.UUID]


class SiteSurveyRowOut(BaseModel):
    field_key: str
    label: str
    group: str
    group_label: str
    kind: str
    options: list[str]
    value: bool | int | str | None = None
    raw_id: int | None = None
    updated_by: uuid.UUID | None = None
    updated_by_name: str | None = None
    updated_at: datetime | None = None


class RawSurveyRowOut(BaseModel):
    id: int
    field_key: str
    registered: bool
    value: bool | int | str | None = None
    captured_at: datetime
    submitted_by: uuid.UUID | None = None
    submitted_by_name: str | None = None
    device_id: str
    source: str
    created_at: datetime


class SiteSurveyValueIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: bool | int | str | None = None


class SiteCreateIn(BaseModel):
    name: str = Field(min_length=1)
    code: str | None = None
    site_type: str | None = None
    status: str | None = None
    address_line1: str | None = None
    address_line2: str | None = None
    city: str | None = None
    region: str | None = None
    postal_code: str | None = None
    country: str = "US"
    latitude: float | None = None
    longitude: float | None = None
    timezone: str | None = None
    dc_provider: str | None = None
    partner_id: uuid.UUID | None = None
    notes: str | None = None
    model_config = ConfigDict(extra="forbid")   # rejects unknown fields


class SiteUpdateIn(BaseModel):
    name: str | None = None
    code: str | None = None
    site_type: str | None = None
    status: str | None = None
    address_line1: str | None = None
    address_line2: str | None = None
    city: str | None = None
    region: str | None = None
    postal_code: str | None = None
    country: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    timezone: str | None = None
    dc_provider: str | None = None
    partner_id: uuid.UUID | None = None
    notes: str | None = None
    model_config = ConfigDict(extra="forbid")   # rejects unknown fields


# ── assets ─────────────────────────────────────────────────────────


class AssetCategoryOut(BaseModel):
    key: str
    label: str
    description: str
    sort_order: int
    color: str
    model_config = ConfigDict(from_attributes=True)


class AssetCategoryCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # slug, not prose — this is a stable identifier and an FK target
    key: str = Field(min_length=1, max_length=40, pattern=r"^[a-z0-9_]+$")
    label: str = Field(min_length=1)
    description: str = ""
    sort_order: int = 0
    color: HexColor


class AssetCategoryUpdateIn(BaseModel):
    label: str | None = None
    description: str | None = None
    sort_order: int | None = None
    color: HexColor | None = None


class AssetModelRef(BaseModel):
    """Read-only catalog summary embedded in asset payloads — this is all a
    client-anchored actor ever sees of the catalog (no knowledge field)."""

    id: uuid.UUID
    make: str
    model: str
    category: str | None = None
    category_label: str | None = None
    category_color: str | None = None
    ru_size: int | None = None


class AssetModelItem(BaseModel):
    id: uuid.UUID
    make: str
    model: str
    category: str | None = None
    category_label: str | None = None
    category_color: str | None = None
    ru_size: int | None = None
    weight_lbs: float | None = None
    weight_kg: float | None = None
    length_in: float | None = None
    width_in: float | None = None
    height_in: float | None = None
    length_cm: float | None = None
    width_cm: float | None = None
    height_cm: float | None = None
    mount_type: str | None = None
    rail_type: str | None = None
    form_factor: str | None = None
    knowledge: str
    review_dismissed_at: datetime | None = None
    private: bool = False
    spec_lookup_skip: bool = False
    specs_looked_up_at: datetime | None = None
    aliases: list[str] = []
    created_at: datetime
    updated_at: datetime


class AssetModelCreateIn(BaseModel):
    make: str = Field(min_length=1)
    model: str = Field(min_length=1)
    category: str | None = None
    ru_size: int | None = Field(default=None, ge=0, le=100)
    weight_lbs: float | None = Field(default=None, ge=0, le=99999)
    weight_kg: float | None = Field(default=None, ge=0, le=99999)
    length_in: float | None = Field(default=None, ge=0, le=99999)
    width_in: float | None = Field(default=None, ge=0, le=99999)
    height_in: float | None = Field(default=None, ge=0, le=99999)
    length_cm: float | None = Field(default=None, ge=0, le=99999)
    width_cm: float | None = Field(default=None, ge=0, le=99999)
    height_cm: float | None = Field(default=None, ge=0, le=99999)
    mount_type: str | None = None
    rail_type: str | None = None
    form_factor: str | None = None
    knowledge: str = ""
    private: bool = False
    spec_lookup_skip: bool = False
    model_config = ConfigDict(extra="forbid")


class AssetModelUpdateIn(BaseModel):
    make: str | None = None
    model: str | None = None
    category: str | None = None
    ru_size: int | None = Field(default=None, ge=0, le=100)
    weight_lbs: float | None = Field(default=None, ge=0, le=99999)
    weight_kg: float | None = Field(default=None, ge=0, le=99999)
    length_in: float | None = Field(default=None, ge=0, le=99999)
    width_in: float | None = Field(default=None, ge=0, le=99999)
    height_in: float | None = Field(default=None, ge=0, le=99999)
    length_cm: float | None = Field(default=None, ge=0, le=99999)
    width_cm: float | None = Field(default=None, ge=0, le=99999)
    height_cm: float | None = Field(default=None, ge=0, le=99999)
    mount_type: str | None = None
    rail_type: str | None = None
    form_factor: str | None = None
    knowledge: str | None = None
    private: bool | None = None
    spec_lookup_skip: bool | None = None
    model_config = ConfigDict(extra="forbid")


class AssetModelAliasesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    aliases: list[str]


class ModelSummary(AssetModelItem):
    asset_count: int = 0
    stock_line_count: int = 0


class ReviewItem(ModelSummary):
    reason: Literal["imported", "duplicate"]
    group_key: str | None = None


class ReviewOut(BaseModel):
    imported: list[ReviewItem]
    duplicates: list[list[ReviewItem]]
    dismissed_count: int


class ReviewDismissIn(BaseModel):
    dismissed: bool
    model_config = ConfigDict(extra="forbid")


class MergeIn(BaseModel):
    source_id: uuid.UUID
    dry_run: bool = False
    model_config = ConfigDict(extra="forbid")


class MergeConflict(BaseModel):
    alias: str
    model_id: uuid.UUID
    make: str
    model: str


class MergePlanOut(BaseModel):
    # On an applied merge `target` is re-read afterwards (post-merge counts
    # and aliases); `source` is always the duplicate as it was BEFORE the
    # merge — the row itself is gone by the time the response is built.
    target: ModelSummary
    source: ModelSummary
    moves: dict[str, int]
    fills: dict[str, float | int | str | None]
    alias_added: str | None
    aliases_after: list[str]
    conflicts: list[MergeConflict]
    can_merge: bool
    applied: bool


class AssetItem(BaseModel):
    id: uuid.UUID
    legacy_id: int | None = None   # the human Asset ID (V2 ids kept; V3 from 100000)
    serial_number: str | None = None
    name: str | None = None
    rfid_tag: str | None = None
    pod_number: str | None = None
    model_id: uuid.UUID | None = None
    model: AssetModelRef | None = None
    client_id: uuid.UUID | None = None
    client_name: str | None = None
    site_id: uuid.UUID | None = None
    site_name: str | None = None
    location_detail: str
    status: str
    status_label: str
    status_color: str
    has_rails: bool | None = None
    last_seen_at: datetime | None = None
    archived_at: datetime | None = None
    created_at: datetime
    # where the asset sits now (assets/placement.py): None unless the actor
    # may see its container / that container's truck
    container_id: uuid.UUID | None = None
    container_name: str | None = None
    truck_id: uuid.UUID | None = None
    truck_name: str | None = None


class AssetCreateIn(BaseModel):
    serial_number: str | None = None
    name: str | None = None
    rfid_tag: str | None = None
    pod_number: str | None = None
    model_id: uuid.UUID | None = None
    client_id: uuid.UUID | None = None
    site_id: uuid.UUID | None = None
    location_detail: str = ""
    status: str | None = None
    has_rails: bool | None = None
    model_config = ConfigDict(extra="forbid")


class AssetUpdateIn(BaseModel):
    serial_number: str | None = None
    name: str | None = None
    rfid_tag: str | None = None
    pod_number: str | None = None
    model_id: uuid.UUID | None = None
    client_id: uuid.UUID | None = None
    site_id: uuid.UUID | None = None
    location_detail: str | None = None
    status: str | None = None
    has_rails: bool | None = None
    model_config = ConfigDict(extra="forbid")


class AssetMoveRow(BaseModel):
    """One move roster row an asset has appeared on — the compact history
    line. Rack, RU, disposition and verification live on the move-row page
    this links to, deliberately not here."""

    row_id: uuid.UUID            # initiative_assets.id — the move-row page key
    initiative_id: uuid.UUID
    initiative_name: str
    initiative_status: str
    initiative_status_label: str
    initiative_status_color: str
    asset_status: str
    asset_status_label: str
    asset_status_color: str
    scheduled_start: datetime | None
    scheduled_end: datetime | None
    added_at: datetime


class ContainerPositionOut(BaseModel):
    """Where a container is on a map: its truck's newest GPS report, its
    site's pin, or nothing (kind "none")."""
    kind: Literal["truck", "site", "none"]
    name: str | None = None
    lat: float | None = None
    lng: float | None = None
    recorded_at: datetime | None = None
    approximate_address: str = ""


class ContainerItem(BaseModel):
    id: uuid.UUID
    name: str
    rfid_tag: str | None = None
    container_type: str | None = None
    type_label: str | None = None
    type_color: str | None = None
    status: str
    status_label: str
    status_color: str
    site_id: uuid.UUID | None = None
    site_name: str | None = None
    initiative_id: uuid.UUID | None = None
    initiative_name: str | None = None
    label_tag: str | None = None
    location_detail: str
    asset_count: int = 0
    last_audit_at: datetime | None = None
    last_validated_at: datetime | None = None
    archived_at: datetime | None = None
    created_at: datetime


class ContainerCreateIn(BaseModel):
    name: str
    rfid_tag: str | None = None
    container_type: str | None = None
    status: str | None = None
    site_id: uuid.UUID | None = None
    initiative_id: uuid.UUID | None = None
    label_tag: str | None = None
    location_detail: str = ""
    model_config = ConfigDict(extra="forbid")


class ContainerUpdateIn(BaseModel):
    name: str | None = None
    rfid_tag: str | None = None
    container_type: str | None = None
    status: str | None = None
    site_id: uuid.UUID | None = None
    initiative_id: uuid.UUID | None = None
    label_tag: str | None = None
    location_detail: str | None = None
    model_config = ConfigDict(extra="forbid")


class ContainerBulkNamingIn(BaseModel):
    """Name = prefix + zero-padded(start + i) + suffix, i = 0..count-1."""

    prefix: str = Field("", max_length=40)
    start: int = Field(1, ge=0)
    pad: int = Field(0, ge=0, le=4)   # never more than four digits of padding
    suffix: str = Field("", max_length=40)
    model_config = ConfigDict(extra="forbid")


class ContainerBulkCreateIn(BaseModel):
    count: int = Field(ge=1, le=500)
    container_type: str
    naming: ContainerBulkNamingIn = ContainerBulkNamingIn()
    initiative_id: uuid.UUID | None = None
    site_id: uuid.UUID | None = None
    status: str | None = None
    tags: dict[str, Annotated[int, Field(ge=0)]] = {}
    model_config = ConfigDict(extra="forbid")


class ContainerBulkCreateOut(BaseModel):
    created: list[ContainerItem]


class ContainerAssetRow(BaseModel):
    asset_id: uuid.UUID
    serial_number: str | None = None
    name: str | None = None
    model_name: str | None = None
    status: str
    status_label: str
    status_color: str
    added_at: datetime
    added_by_name: str | None = None
    # the full record; null where the actor may not view that asset
    asset: AssetItem | None = None


class ContainerAssetsAddIn(BaseModel):
    asset_ids: list[uuid.UUID]
    model_config = ConfigDict(extra="forbid")


class RawScanItem(BaseModel):
    """One raw (unprocessed) scan — the inbox row, read-only."""

    id: int
    scanned_value: str
    scan_type: str
    scan_type_label: str
    scan_type_color: str
    status: str | None = None
    status_label: str | None = None
    status_color: str | None = None
    scanned_at: datetime
    device_id: str
    operator_id: uuid.UUID | None = None
    operator_name: str | None = None
    site_id: uuid.UUID | None = None
    site_name: str | None = None
    location_detail: str
    source: str
    created_at: datetime


class RawScanPage(BaseModel):
    """One page of the Raw scans list. `total` counts every matching row,
    not only this page; `next_cursor` is null on the last page."""

    rows: list[RawScanItem]
    next_cursor: str | None = None
    total: int


class RawScanFacet(BaseModel):
    """One distinct displayed value of a Raw scans column and its row count."""

    value: str
    count: int


class StatusProvenanceOut(BaseModel):
    """When (and via what) a row's status became its current value —
    the payload behind every list's status-chip hover popup."""

    status: str
    changed_at: datetime | None = None
    source: Literal["scan", "edit"] | None = None
    scan_type: str | None = None
    scan_type_label: str | None = None
    scan_type_color: str | None = None
    device_id: str | None = None
    site_name: str | None = None
    actor_name: str | None = None


class ScanDailyStat(BaseModel):
    """Raw-scan count for one UTC day — the dashboard's activity chart."""

    day: date
    count: int


class ProcessedScanItem(BaseModel):
    """One matched scan — raw context plus the match resolution."""

    id: uuid.UUID
    scanned_value: str
    scan_type: str
    scan_type_label: str
    scan_type_color: str
    status: str | None = None
    status_label: str | None = None
    status_color: str | None = None
    scanned_at: datetime
    device_id: str
    operator_id: uuid.UUID | None = None
    operator_name: str | None = None
    site_id: uuid.UUID | None = None
    site_name: str | None = None
    location_detail: str
    source: str
    raw_scan_id: int | None = None
    match_type: str
    match_type_label: str
    match_type_color: str
    asset_id: uuid.UUID | None = None
    container_id: uuid.UUID | None = None
    person_id: uuid.UUID | None = None
    matched_name: str | None = None
    processed_at: datetime
    archived_at: datetime | None = None
    created_at: datetime
    off_move: bool = False


class ProcessedScanPatch(BaseModel):
    """God-edit surface — historical-context fixes only. Match fields
    are deliberately absent: re-matching is the (future) processor's job."""

    site_id: uuid.UUID | None = None
    location_detail: str | None = None
    operator_id: uuid.UUID | None = None
    model_config = ConfigDict(extra="forbid")


class PeopleFlowEvent(BaseModel):
    """One debounced walk-by — a person badge read, folded per burst."""

    person_id: uuid.UUID
    display_name: str
    avatar_url: str | None
    device_id: str
    site_name: str | None
    scanned_at: datetime


class PeopleFlowOut(BaseModel):
    """The People Dashboard's walk-by rail: debounced events plus the
    day's raw (pre-debounce) counts, so the KPIs ride the same call."""

    events: list[PeopleFlowEvent]
    distinct_people_today: int
    person_scans_today: int


class AssetScanItem(BaseModel):
    """One processed scan of a given asset — the per-asset history row
    (initiative roster expansion). Match fields omitted: they are the
    asset by construction."""

    id: uuid.UUID
    scanned_value: str
    scan_type: str
    scan_type_label: str
    scan_type_color: str
    status: str | None = None
    status_label: str | None = None
    status_color: str | None = None
    scanned_at: datetime
    processed_at: datetime
    device_id: str
    operator_id: uuid.UUID | None = None
    operator_name: str | None = None
    site_id: uuid.UUID | None = None
    site_name: str | None = None
    location_detail: str
    source: str
    off_move: bool = False


class NoteOut(BaseModel):
    id: uuid.UUID
    entity_type: str
    entity_id: uuid.UUID
    body: str
    visibility: str
    created_by: uuid.UUID | None = None
    author_name: str | None = None
    created_at: datetime
    updated_at: datetime


VisibilityLevel = Literal["everyone", "internal", "admin"]


class AttachmentUpdateIn(BaseModel):
    visibility: VisibilityLevel
    model_config = ConfigDict(extra="forbid")


class NoteCreateIn(BaseModel):
    entity_type: str
    entity_id: uuid.UUID
    body: str = Field(min_length=1)
    visibility: VisibilityLevel = "everyone"
    model_config = ConfigDict(extra="forbid")


class NoteUpdateIn(BaseModel):
    body: str | None = Field(default=None, min_length=1)
    visibility: VisibilityLevel | None = None
    model_config = ConfigDict(extra="forbid")


class GodModeIn(BaseModel):
    word: str


# ── pending deletes (god-mode banner) ─────────────────────────────


class PendingDeleteOut(BaseModel):
    id: uuid.UUID
    entity_type: str
    entity_id: uuid.UUID
    entity_label: str
    marked_by: uuid.UUID | None = None
    marked_by_name: str | None = None
    marked_at: datetime


class PendingDeleteCreateIn(BaseModel):
    entity_type: str
    entity_id: uuid.UUID
    entity_label: str = ""
    model_config = ConfigDict(extra="forbid")


class PendingDeleteReference(BaseModel):
    """One (table, column) elsewhere in the schema that still points at a
    reconcile target — the detail behind an fk_violation failure."""

    table: str
    column: str
    nullable: bool
    # True when force mode deletes these rows instead of nulling the column:
    # association rows the record is a side of (a crate's packing list, but
    # not for the person who packed it), rows that go with the record
    # (cascade.DELETED_WITH_TARGET: contacts, a move's kiosk sign-ins), and
    # rows the database deletes (ON DELETE CASCADE)
    purgeable: bool = False
    # True when force mode would have to null this column and a CHECK refuses
    # that on at least one of these rows (e.g. a scan matched to this record,
    # processed_scans_match_target_chk): the force delete can't go through.
    # A CHECK that only mentions the column doesn't count.
    check_guarded: bool = False
    # True when the foreign key itself declares ON DELETE CASCADE or SET
    # NULL: the database deletes the rows or clears the column with the
    # record, so it never blocked anything and must not be reported as a
    # blocker. Force mode leaves these to the database.
    db_handled: bool = False
    count: int
    labels: list[str] = []


class PendingDeleteFailure(BaseModel):
    entity_type: str
    entity_id: uuid.UUID
    label: str
    reason: str
    references: list[PendingDeleteReference] = []


class PendingDeleteReconcileOut(BaseModel):
    deleted: int
    failed: list[PendingDeleteFailure] = []


class CascadeStepOut(BaseModel):
    """One (table, column) a cascade delete touches, and how. Validated
    straight from the engine's CascadeStep dataclasses (CascadePlanOut(
    **plan.__dict__) in the preview endpoint), hence from_attributes."""

    model_config = ConfigDict(from_attributes=True)

    table: str
    column: str
    action: str          # purge | clear | db_cascade | db_set_null
    count: int
    labels: list[str] = []
    depth: int


class CascadePlanOut(BaseModel):
    entity_type: str
    entity_id: uuid.UUID
    label: str
    steps: list[CascadeStepOut] = []
    # non-empty means the cascade will refuse to run, with these reasons
    blocked: list[str] = []
    total_rows_deleted: int
    total_rows_cleared: int
    # rows the DATABASE destroys via ON DELETE CASCADE — not part of
    # total_rows_deleted, which is only this walk's own DELETEs
    total_rows_db_deleted: int


class CascadeDeleteIn(BaseModel):
    """The record's own label, typed by the operator. Guards against a
    stale preview in a forgotten browser tab destroying the wrong row."""

    confirm_label: str
    model_config = ConfigDict(extra="forbid")


# ── db backups ───────────────────────────────────────────────────────


class DbBackupItem(BaseModel):
    id: uuid.UUID
    filename: str
    size_bytes: int
    encrypted: bool = True
    # 'manual' (Dev -> Database -> Backups) or 'testing_snapshot' (taken
    # automatically at the start of a DB testing session) — the Backups
    # tab labels the latter with a chip.
    purpose: str = "manual"
    created_at: datetime
    created_by: uuid.UUID | None = None
    created_by_name: str | None = None
    # only populated on create (a fresh presigned link); list rows leave
    # this None — a caller wanting to download an older backup hits the
    # dedicated download endpoint for a freshly-signed URL instead
    download_url: str | None = None


class DbBackupCreateIn(BaseModel):
    """encrypt=True (the default) seals the dump with the caller's own
    account password, which must be supplied and is verified first.
    encrypt=False produces a plain .sql dump — password stays unused."""

    encrypt: bool = True
    password: str | None = None
    model_config = ConfigDict(extra="forbid")


# ── db testing mode ───────────────────────────────────────────────────


class DbTestingSessionOut(BaseModel):
    id: uuid.UUID
    status: str
    snapshot_backup_id: uuid.UUID | None = None
    # db_backups.filename for snapshot_backup_id — null while snapshotting
    # (no backup row yet) or if the backup row is gone.
    snapshot_filename: str | None = None
    started_by: uuid.UUID | None = None
    started_by_name: str | None = None
    started_at: datetime
    ended_at: datetime | None = None
    ended_with: str | None = None
    error: str | None = None


class DbTestingTableChange(BaseModel):
    table: str
    before: int
    after: int
    delta: int


class DbTestingChanges(BaseModel):
    audit_rows: int
    tables: list[DbTestingTableChange] = []
    since: datetime


class DbTestingStatusOut(BaseModel):
    session: DbTestingSessionOut | None = None
    changes: DbTestingChanges | None = None
    recent: list[DbTestingSessionOut] = []
    worker_online: bool


class DbTestingStartIn(BaseModel):
    password: str
    model_config = ConfigDict(extra="forbid")


class DbTestingEndIn(BaseModel):
    password: str
    revert: bool
    model_config = ConfigDict(extra="forbid")


# ── initiatives ────────────────────────────────────────────────────


_HEX_COLOR_RE = re.compile(r"#([0-9a-f]{3}|[0-9a-f]{6})\Z", re.IGNORECASE)


def _normalize_color(v: str | None) -> str | None:
    """Initiative color: strip; empty -> None; accept `#rgb` or `#rrggbb`
    in any case and store lowercase `#rrggbb`. Anything else is rejected,
    so the portal only ever has one shape to parse.

    Not the `HexColor` annotated type above: this field is typed by hand
    into a wheel's hex readout, so it has to expand the three-digit form,
    and it reports `invalid_color` rather than a raw pattern message —
    same shape as `_normalize_website`."""
    if v is None:
        return None
    v = v.strip()
    if not v:
        return None
    if not _HEX_COLOR_RE.match(v):
        raise ValueError("invalid_color")
    v = v.lower()
    if len(v) == 4:
        v = "#" + "".join(c * 2 for c in v[1:])
    return v


INITIATIVE_CODE_MAX = 32


def _normalize_initiative_code(v: str | None) -> str | None:
    """Initiative code: strip; empty -> None (no code); at most
    INITIATIVE_CODE_MAX characters after the strip (`code_too_long`)."""
    if v is None:
        return None
    v = v.strip()
    if not v:
        return None
    if len(v) > INITIATIVE_CODE_MAX:
        raise ValueError("code_too_long")
    return v


class InitiativeItem(BaseModel):
    id: uuid.UUID
    name: str
    code: str | None = None
    description: str | None = None
    color: str | None = None   # stored value, not a fallback; null = unset
    initiative_type: str
    type_label: str
    type_color: str
    sub_type: str | None = None
    sub_type_label: str | None = None
    sub_type_color: str | None = None
    status: str
    status_label: str
    status_color: str
    client_id: uuid.UUID | None = None
    client_name: str | None = None
    site_id: uuid.UUID | None = None
    site_name: str | None = None
    location: str | None = None
    scheduled_start: datetime | None = None
    scheduled_end: datetime | None = None
    sky_command_project_id: str | None = None
    origin_site_id: uuid.UUID | None = None
    origin_site_name: str | None = None
    destination_site_id: uuid.UUID | None = None
    destination_site_name: str | None = None
    real_start_at: datetime | None = None
    real_end_at: datetime | None = None
    priority_devices: bool | None = None
    shipping_types: list[str] = []
    shipping_partner_id: uuid.UUID | None = None
    shipping_partner_name: str | None = None
    origin_tech_partner_id: uuid.UUID | None = None
    origin_cable_partner_id: uuid.UUID | None = None
    origin_logistics_partner_id: uuid.UUID | None = None
    destination_tech_partner_id: uuid.UUID | None = None
    destination_cable_partner_id: uuid.UUID | None = None
    destination_logistics_partner_id: uuid.UUID | None = None
    origin_vendor_involved: bool | None = None
    destination_vendor_involved: bool | None = None
    people_count: int = 0
    links_count: int = 0
    parent_id: uuid.UUID | None = None
    parent_role: str | None = None
    archived_at: datetime | None = None
    created_at: datetime
    kiosk_password_set: bool = False
    # the learning invites' send time (sent, or scheduled): the timeline marker
    learning_send_at: datetime | None = None


class InitiativePersonRow(BaseModel):
    id: uuid.UUID
    person_id: uuid.UUID
    person_name: str
    work_type: str | None = None
    work_type_label: str | None = None
    work_type_color: str | None = None
    site_worked_id: uuid.UUID | None = None
    site_worked_name: str | None = None
    rating: int | None = None
    created_at: datetime


class InitiativeLinkRow(BaseModel):
    """One link, described from one side: `other_*` is the initiative at
    the far end (the child when listed under links_children, the parent
    when under links_parents)."""

    id: uuid.UUID
    other_id: uuid.UUID
    other_name: str
    other_type: str
    other_type_label: str
    other_type_color: str
    other_status_label: str
    other_status_color: str
    role: str | None = None
    sort_order: int | None = None
    notes: str | None = None
    created_at: datetime


class InitiativeDetailOut(InitiativeItem):
    people: list[InitiativePersonRow] = []
    links_children: list[InitiativeLinkRow] = []
    links_parents: list[InitiativeLinkRow] = []


class KioskPasswordOut(BaseModel):
    """GET /initiatives/{id}/kiosk-password — admin reveal."""

    password: str | None


class InitiativeNextColorOut(BaseModel):
    """Response for GET /initiatives/next-color."""

    color: str


class InitiativeLinksOut(BaseModel):
    """Response for GET /initiatives/{id}/links."""

    children: list[InitiativeLinkRow] = []
    parents: list[InitiativeLinkRow] = []


class InitiativeCreateIn(BaseModel):
    name: str
    initiative_type: str
    code: str | None = None    # stripped; "" -> None; unique when set (409 code_in_use)
    description: str | None = None
    color: str | None = None   # omitted on create -> one is assigned
    sub_type: str | None = None
    status: str | None = None
    client_id: uuid.UUID | None = None
    site_id: uuid.UUID | None = None
    location: str | None = None
    scheduled_start: datetime | None = None
    scheduled_end: datetime | None = None
    sky_command_project_id: str | None = None
    origin_site_id: uuid.UUID | None = None
    destination_site_id: uuid.UUID | None = None
    real_start_at: datetime | None = None
    real_end_at: datetime | None = None
    priority_devices: bool | None = None
    shipping_types: list[str] | None = None
    shipping_partner_id: uuid.UUID | None = None
    origin_tech_partner_id: uuid.UUID | None = None
    origin_cable_partner_id: uuid.UUID | None = None
    origin_logistics_partner_id: uuid.UUID | None = None
    destination_tech_partner_id: uuid.UUID | None = None
    destination_cable_partner_id: uuid.UUID | None = None
    destination_logistics_partner_id: uuid.UUID | None = None
    origin_vendor_involved: bool | None = None
    destination_vendor_involved: bool | None = None
    model_config = ConfigDict(extra="forbid")

    @field_validator("color")
    @classmethod
    def _color_normalized(cls, v: str | None) -> str | None:
        return _normalize_color(v)

    @field_validator("code")
    @classmethod
    def _code_normalized(cls, v: str | None) -> str | None:
        return _normalize_initiative_code(v)


class InitiativeUpdateIn(InitiativeCreateIn):
    """PATCH body — same fields, everything optional. `color: null` is
    honored as "clear it" (the route's exclude_unset dump keeps the
    difference between omitted and explicitly null)."""

    name: str | None = None
    initiative_type: str | None = None
    # the move's kiosk password (admin rank): absent = unchanged, null or
    # "" = clear. The route reads model_fields_set to tell absent from null.
    kiosk_password: str | None = Field(default=None, max_length=200)
    model_config = ConfigDict(extra="forbid")


class InitiativePersonAddIn(BaseModel):
    person_id: uuid.UUID
    work_type: str | None = None
    site_worked_id: uuid.UUID | None = None
    rating: int | None = None
    model_config = ConfigDict(extra="forbid")


class InitiativePersonUpdateIn(BaseModel):
    work_type: str | None = None
    site_worked_id: uuid.UUID | None = None
    rating: int | None = None
    model_config = ConfigDict(extra="forbid")


class InitiativeLinkAddIn(BaseModel):
    child_id: uuid.UUID
    role: str | None = None
    sort_order: int | None = None
    notes: str | None = None
    model_config = ConfigDict(extra="forbid")


class InitiativeLinkUpdateIn(BaseModel):
    role: str | None = None
    sort_order: int | None = None
    notes: str | None = None
    model_config = ConfigDict(extra="forbid")


class InitiativeAssetSummary(BaseModel):
    """Embedded read-only asset summary on a move-asset row."""

    id: uuid.UUID
    legacy_id: int | None = None
    serial_number: str | None = None
    name: str | None = None
    rfid_tag: str | None = None
    pod_number: str | None = None
    model_make: str | None = None
    model_name: str | None = None
    ru_size: int | None = None
    model_form_factor: str | None = None
    model_category: str | None = None
    model_category_label: str | None = None
    model_category_color: str | None = None
    location_detail: str | None = None
    client_name: str | None = None
    status: str
    status_label: str
    status_color: str
    # where the asset sits now (assets/placement.py): None unless the actor
    # may see its container / that container's truck
    container_id: uuid.UUID | None = None
    container_name: str | None = None
    truck_id: uuid.UUID | None = None
    truck_name: str | None = None


class InitiativeAssetOut(BaseModel):
    id: uuid.UUID
    asset_id: uuid.UUID
    priority_wave: str | None = None
    disposition: str | None = None
    owner: str | None = None
    source_rack: str | None = None
    source_ru: float | None = None
    source_verified: bool | None = None
    source_position: str | None = None
    source_pod: str | None = None
    destination_rack: str | None = None
    destination_ru: float | None = None
    destination_verified: bool | None = None
    destination_position: str | None = None
    destination_pod: str | None = None
    cable_info: str | None = None
    vendor_involved: bool | None = None
    status: str
    status_label: str
    status_color: str
    created_at: datetime
    updated_at: datetime
    ft_updated_at: datetime | None = None
    ft_location_changed: bool = False
    ft_changes: dict | None = None
    ft_flagged: bool = False
    asset: InitiativeAssetSummary


class InitiativeAssetsAddIn(BaseModel):
    asset_ids: list[uuid.UUID]
    model_config = ConfigDict(extra="forbid")


class InitiativeAssetUpdateIn(BaseModel):
    priority_wave: str | None = Field(None, max_length=30)
    disposition: str | None = None
    owner: str | None = None
    source_rack: str | None = None
    source_ru: str | float | int | None = None
    source_verified: bool | None = None
    source_position: str | None = None
    source_pod: str | None = None
    destination_rack: str | None = None
    destination_ru: str | float | int | None = None
    destination_verified: bool | None = None
    destination_position: str | None = None
    destination_pod: str | None = None
    cable_info: str | None = None
    vendor_involved: bool | None = None
    status: str | None = None
    model_config = ConfigDict(extra="forbid")


class PlacementRecheckOut(BaseModel):
    """Result of POST /initiatives/{id}/assets/recheck-placement."""

    checked: int
    collisions: int
    orphans: int
    cleared: int


class ImportCommitIn(BaseModel):
    """Optional body of POST /initiatives/assets/import-jobs/{id}/commit.
    Values are checked by the route (not here) so a bad one answers with the
    exact `invalid_client_choice` code instead of FastAPI's validation shape."""

    client_choices: dict[str, str] | None = None


# A header or sheet name. A null character can't be stored in JSONB.
FtName = Annotated[str, StringConstraints(pattern=r"^[^\x00]*$")]
FtField = Literal[*CANONICAL]


class FtColumnIn(BaseModel):
    """One column's match. `stripped` is a skipped column that was left out of
    the uploaded file; what is saved has it only when true."""

    model_config = ConfigDict(extra="forbid", strict=True)

    header: FtName
    target: FtField | None
    stripped: bool = False

    @model_validator(mode="after")
    def _only_a_skipped_one(self) -> "FtColumnIn":
        if self.stripped and self.target:
            raise ValueError("a stripped column has no target")
        return self

    @model_serializer(mode="wrap")
    def _stripped_only_when_true(self, handler: SerializerFunctionWrapHandler):
        return {k: v for k, v in handler(self).items() if k != "stripped" or v}


class FtMatchesIn(BaseModel):
    """One version's column matches (imports/ft_matches.py has the meaning)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    columns: dict[str, FtColumnIn]
    last_targets: list[FtField] | None
    sheet: FtName | None
    header_row: Annotated[int, Field(ge=1)] | None

    @model_validator(mode="after")
    def _check_columns(self) -> "FtMatchesIn":
        if any(key != column.header.lower() for key, column in self.columns.items()):
            raise ValueError("a key is its header in lower case")
        targets = [column.target for column in self.columns.values() if column.target]
        if len(targets) != len(set(targets)):
            raise ValueError("two columns have one target")
        return self


class FtUploadIn(BaseModel):
    """The `ft` form field of the two From-To uploads, a JSON string: where
    the header was in the client's file, the client's name for each header in
    the uploaded one (None for a column we added), and the matches to save."""

    model_config = ConfigDict(extra="forbid", strict=True)

    header_row: Annotated[int, Field(ge=1)]
    names: dict[FtName, FtName | None]
    matches: FtMatchesIn | None


class ImportJobOut(BaseModel):
    """import_jobs row as served to the portal's polling loop."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    initiative_id: uuid.UUID | None = None
    kind: str
    filename: str
    options: dict
    phase: str
    status: str
    total_rows: int
    processed_rows: int
    created_count: int
    updated_count: int
    error_count: int
    results: dict | None = None
    error: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None

    @field_validator("options")
    @classmethod
    def _without_worker_keys(cls, value: dict) -> dict:
        # generated_serials alone is one entry per row without a serial, and
        # the page polls this while the job runs
        return without_worker_keys(value)


# ── bulk: create a move in steps ────────────────────────────────────

class MoveSetupMoveIn(InitiativeCreateIn):
    """Step 1 — every "New initiative" field; the type is always a move
    (the route overwrites whatever is sent)."""

    initiative_type: str = "move"


class MoveSetupCratesIn(BaseModel):
    # count/start ranges are the naming rule's, so they fail as sentences
    convention: str = Field(max_length=60)
    count: int
    start: int = 1
    container_type: str | None = None
    tags: dict[str, Annotated[int, Field(ge=0)]] = {}
    model_config = ConfigDict(extra="forbid")


class MoveSetupTrucksIn(BaseModel):
    convention: str = Field(max_length=60)
    count: int
    start: int = 1
    model_config = ConfigDict(extra="forbid")


class MoveSetupPatchIn(BaseModel):
    move: MoveSetupMoveIn | None = None
    crates: MoveSetupCratesIn | None = None
    trucks: MoveSetupTrucksIn | None = None
    skip: list[Literal["assets", "crates", "trucks"]] = []
    model_config = ConfigDict(extra="forbid")


class MoveSetupNamesOut(BaseModel):
    names: list[str]
    clashes: list[str]
    error: str | None = None


class MoveSetupPreviewsOut(BaseModel):
    crates: MoveSetupNamesOut | None = None
    trucks: MoveSetupNamesOut | None = None


class MoveSetupOut(BaseModel):
    id: uuid.UUID
    status: str
    error: str | None = None
    payload: dict | None = None
    initiative_id: uuid.UUID | None = None
    total_rows: int
    processed_rows: int
    results: dict | None = None
    created_at: datetime
    previews: MoveSetupPreviewsOut | None = None


# ── system ────────────────────────────────────────────────────────

class BlockedAddressOut(BaseModel):
    """One row of System › Blocked addresses (SS-487). `status` comes from
    the block's state, not its `permanent` flag: a cleared permanent block
    is "ended"."""
    address: str
    status: Literal["blocked", "permanent", "ended"]
    level: int
    blocked_at: datetime
    ends_at: datetime | None
    ended_at: datetime | None
    times_blocked: int
    failure_count: int
    last_route: str
    first_blocked_at: datetime
    cleared_at: datetime | None
    cleared_by_name: str | None
    made_permanent_at: datetime | None
    made_permanent_by_name: str | None
    # Sign-in attempts this block turned away, and the latest one's time.
    attempts_while_blocked: int
    last_attempt_at: datetime | None


class BlockedAddressActionIn(BaseModel):
    # In the body, not the path: an IPv6 key holds a "/".
    address: str = Field(max_length=64)


class SystemProcessOut(BaseModel):
    name: str
    kind: str
    status: str                      # derived: running | paused | stopped | failed
    pid: int | None = None
    hostname: str
    started_at: datetime | None = None
    heartbeat_at: datetime | None = None
    stopped_at: datetime | None = None
    uptime_seconds: int | None = None
    meta: dict


class BackgroundStatusOut(BaseModel):
    """Aggregate worker health for the public status page — counts only,
    never process names."""

    state: Literal["running", "down", "paused"]
    running: int
    total: int


class AppsStatusOut(BaseModel):
    """Which optional apps this environment runs (SS_APPS): the portal hides
    its links to an app that is off."""

    wiki: bool = True
    kiosk: bool = True
    learn: bool = True
    devices: bool = True


class SystemStatusOut(BaseModel):
    """Public (unauthenticated) portal status — banners + read-only state."""

    read_only: bool
    read_only_message: str
    workers_paused: bool
    banner: str | None
    totp_trust_days: int
    email_enabled: bool = False
    push_enabled: bool = False
    password_reset_ttl_minutes: int = 15
    password_min_length: int = 8
    background: BackgroundStatusOut | None = None
    apps: AppsStatusOut = Field(default_factory=AppsStatusOut)


class AdminConfigOut(BaseModel):
    read_only: bool
    read_only_message: str
    pause_workers: bool
    banner_enabled: bool
    banner_message: str


class SecurityConfigOut(BaseModel):
    two_factor_enabled: bool
    two_factor_required: bool
    password_expiry_enabled: bool
    password_expiry_days: int
    password_history_count: int
    password_expiry_since: datetime | None


class SecurityConfigIn(BaseModel):
    """Partial update — only sent fields change. `two_factor_required`
    implies `two_factor_enabled`; turning enabled off clears required.
    `password_expiry_since` is never accepted: the server stamps it when
    `password_expiry_enabled` flips on and clears it when it flips off."""

    model_config = ConfigDict(extra="forbid")

    two_factor_enabled: bool | None = None
    two_factor_required: bool | None = None
    password_expiry_enabled: bool | None = None
    password_expiry_days: int | None = None
    password_history_count: int | None = None


LEARNING_LANGUAGES = learning_languages.CODES
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
# settings that may be cleared back to null (null = the rule is off)
_LEARNING_NULLABLE = ("general_code_days", "default_validity_days", "retention_days")


# the learning email kinds whose subject and intro settings can override
# (learning/emails.py TEMPLATES); a subject is one header line, capped at
# learning/emails.SUBJECT_MAX
LEARNING_EMAIL_KINDS = ("invite", "reminder", "complete", "new_version", "link")
LEARNING_SUBJECT_MAX = 200


class LearningEmailText(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str = Field(max_length=LEARNING_SUBJECT_MAX)
    intro: str


class LearningSettingsOut(BaseModel):
    code_max_failures: int
    code_lockout_seconds: int
    ip_limit: int
    ip_window_seconds: int
    global_limit: int
    general_code_days: int | None
    default_validity_days: int | None
    invite_offset_days: int
    invite_time: str
    reminder_offsets: list[int]
    due_offset_days: int
    retention_days: int | None
    brand_line: str
    email_text: dict[str, dict[str, LearningEmailText]]
    languages: list[str]
    # every language that can be switched on (learning/languages.py)
    available_languages: list[str] = Field(default_factory=lambda: list(LEARNING_LANGUAGES))


class LearningSettingsIn(BaseModel):
    """Partial update — only sent fields change. general_code_days,
    default_validity_days and retention_days accept an explicit null (the
    rule is off); every other field rejects null. `languages` must include
    "en" and stay within learning/languages.py's catalog."""

    model_config = ConfigDict(extra="forbid")

    code_max_failures: int | None = Field(default=None, ge=1)
    code_lockout_seconds: int | None = Field(default=None, ge=1)
    ip_limit: int | None = Field(default=None, ge=1)
    ip_window_seconds: int | None = Field(default=None, ge=1)
    global_limit: int | None = Field(default=None, ge=1)
    general_code_days: int | None = Field(default=None, ge=1)
    default_validity_days: int | None = Field(default=None, ge=1)
    invite_offset_days: int | None = Field(default=None, ge=1)
    invite_time: str | None = None
    reminder_offsets: list[Annotated[int, Field(ge=0, le=365)]] | None = None
    due_offset_days: int | None = Field(default=None, ge=1)
    retention_days: int | None = Field(default=None, ge=1)
    brand_line: str | None = None
    email_text: dict[str, dict[str, LearningEmailText]] | None = None
    languages: list[str] | None = None

    @model_validator(mode="after")
    def _check(self):
        for key in self.model_fields_set:
            if getattr(self, key) is None and key not in _LEARNING_NULLABLE:
                raise ValueError(f"{key} cannot be null")
        if self.invite_time is not None and not _HHMM.match(self.invite_time):
            raise ValueError("invite_time must be HH:MM")
        offsets = self.reminder_offsets
        if offsets is not None and len(set(offsets)) != len(offsets):
            raise ValueError("reminder_offsets must be unique")
        langs = self.languages
        if langs is not None:
            if len(set(langs)) != len(langs) or not set(langs) <= set(LEARNING_LANGUAGES):
                raise ValueError("languages must be unique and supported")
            if "en" not in langs:
                raise ValueError("languages must include en")
        if not set(self.email_text or {}) <= set(LEARNING_EMAIL_KINDS):
            raise ValueError("email_text kinds must be within "
                             + ", ".join(LEARNING_EMAIL_KINDS))
        for by_lang in (self.email_text or {}).values():
            if not set(by_lang) <= set(LEARNING_LANGUAGES):
                raise ValueError("email_text languages must be supported")
        return self


class AiLookupConfigOut(BaseModel):
    background_enabled: bool
    auto_apply: bool
    fields_specs: bool
    fields_mounting: bool
    fields_knowledge: bool
    retry_after_days: int
    effort: Literal["low", "medium", "high"]


class AiLookupConfigIn(BaseModel):
    """Partial update — only sent fields change. retry_after_days 0 = never
    retry a looked-up model automatically."""

    model_config = ConfigDict(extra="forbid")

    background_enabled: bool | None = None
    auto_apply: bool | None = None
    fields_specs: bool | None = None
    fields_mounting: bool | None = None
    fields_knowledge: bool | None = None
    retry_after_days: int | None = Field(default=None, ge=0, le=3650)
    effort: Literal["low", "medium", "high"] | None = None


class LabelSettingsOut(BaseModel):
    auto_generate_on_location_update: bool


class LabelSettingsIn(BaseModel):
    """Partial update — only sent fields change."""

    model_config = ConfigDict(extra="forbid")

    auto_generate_on_location_update: bool | None = None


class EmailConfigOut(BaseModel):
    """Developer › System Config › Email: the test inbox switch."""

    test_inbox_enabled: bool
    test_inbox_address: str


class EmailConfigIn(BaseModel):
    """Partial update — only sent fields change. The route checks the address,
    so that its errors name the field as the logging config's do."""

    model_config = ConfigDict(extra="forbid")

    test_inbox_enabled: bool | None = None
    test_inbox_address: str | None = Field(default=None, max_length=254)


class RevokeAllSessionsOut(BaseModel):
    revoked_sessions: int
    revoked_people: int


class BrandingOut(BaseModel):
    """System settings › Branding: the company staff ID badges name and
    show. `logo_url` is a short-lived link to the stored original."""
    company_name: str
    has_logo: bool
    logo_url: str | None


class BrandingIn(BaseModel):
    """PATCH /system/branding: the company name, trimmed before its
    200-character cap (never blank). The logo has its own routes."""
    model_config = ConfigDict(extra="forbid")

    company_name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]


class AdminConfigIn(BaseModel):
    """Partial update — only sent fields change."""

    model_config = ConfigDict(extra="forbid")

    read_only: bool | None = None
    read_only_message: str | None = Field(default=None, max_length=300)
    pause_workers: bool | None = None
    banner_enabled: bool | None = None
    banner_message: str | None = Field(default=None, max_length=300)


class LogEntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    level: str
    levelno: int
    logger: str
    message: str
    at: datetime


class LogPageOut(BaseModel):
    entries: list[LogEntryOut]
    has_more: bool


# ── time ──────────────────────────────────────────────────────────

class TimeEntryItem(BaseModel):
    """One clock-in/clock-out span — denormalized for the timesheet lists
    and the punch-clock widget."""

    id: uuid.UUID
    person_id: uuid.UUID
    person_name: str
    initiative_id: uuid.UUID | None = None
    initiative_name: str | None = None
    site_id: uuid.UUID | None = None
    site_name: str | None = None
    clock_in_at: datetime
    clock_out_at: datetime | None = None
    break_minutes: int
    minutes: int
    status: str
    status_label: str
    status_color: str
    source: str
    notes: str
    adjusted: bool
    adjust_reason: str | None = None
    approved_by: uuid.UUID | None = None
    approved_by_name: str | None = None
    approved_at: datetime | None = None
    reject_reason: str | None = None
    created_at: datetime
    updated_at: datetime


class TimeSummaryPerson(BaseModel):
    person_id: uuid.UUID
    person_name: str
    approved_minutes: int
    pending_minutes: int
    entry_count: int
    last_entry_at: datetime | None = None


class TimeSummaryOut(BaseModel):
    approved_minutes: int
    pending_minutes: int
    open_count: int
    people: list[TimeSummaryPerson]


class TimeDayStat(BaseModel):
    day: date
    minutes: int


class TimeStatsSummaryOut(BaseModel):
    clocked_in: int
    pending_entries: int
    minutes_today: int
    days: list[TimeDayStat]


class PunchOption(BaseModel):
    id: uuid.UUID
    name: str


class TimeMeOut(BaseModel):
    open: TimeEntryItem | None = None
    entries: list[TimeEntryItem]


class TimePunchOptionsOut(BaseModel):
    initiatives: list[PunchOption]
    sites: list[PunchOption]


class ClockInIn(BaseModel):
    initiative_id: uuid.UUID | None = None
    site_id: uuid.UUID | None = None
    notes: str | None = None
    model_config = ConfigDict(extra="forbid")


class ClockOutIn(BaseModel):
    notes: str | None = None
    break_minutes: int | None = None
    model_config = ConfigDict(extra="forbid")


class TimeEntryCreateIn(BaseModel):
    person_id: uuid.UUID
    clock_in_at: datetime
    clock_out_at: datetime
    initiative_id: uuid.UUID | None = None
    site_id: uuid.UUID | None = None
    break_minutes: int | None = None
    notes: str | None = None
    model_config = ConfigDict(extra="forbid")


class TimeEntryPatchIn(BaseModel):
    clock_in_at: datetime | None = None
    clock_out_at: datetime | None = None
    break_minutes: int | None = None
    initiative_id: uuid.UUID | None = None
    site_id: uuid.UUID | None = None
    notes: str | None = None
    adjust_reason: str | None = None
    model_config = ConfigDict(extra="forbid")


class TimeEntryRejectIn(BaseModel):
    reason: str = Field(min_length=1)
    model_config = ConfigDict(extra="forbid")


class TimeBulkFilterIn(BaseModel):
    """The Timesheet's server-side filters. `from` / `to` bound clock-in,
    inclusive at both ends — GET /time/entries' since / until."""
    person_id: uuid.UUID | None = None
    initiative_id: uuid.UUID | None = None
    site_id: uuid.UUID | None = None
    from_: datetime | None = Field(default=None, alias="from")
    to: datetime | None = None
    # Bulk approve only: the dry run's `as_of`. Entries created after it
    # (after the count the admin confirmed) are left alone.
    as_of: datetime | None = None
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class TimeBulkApproveIn(BaseModel):
    """Exactly one of `entry_ids` (the ticked rows) or `filter` (every
    pending entry the filters match); the route enforces "exactly one"."""
    entry_ids: list[uuid.UUID] | None = None
    filter: TimeBulkFilterIn | None = None
    model_config = ConfigDict(extra="forbid")


class TimeBulkRejectIn(BaseModel):
    entry_ids: list[uuid.UUID]
    reason: str
    model_config = ConfigDict(extra="forbid")


class NotificationGroupCreateIn(BaseModel):
    """A group is a name and a description. It carries no delivery settings (a person's
    own switches and schedule decide email) and no categories (what it hears about is
    its watches), so a body that still sends either is refused."""
    name: str
    description: str = ""
    model_config = ConfigDict(extra="forbid")


class NotificationGroupPatchIn(BaseModel):
    name: str | None = None
    description: str | None = None
    enabled: bool | None = None
    model_config = ConfigDict(extra="forbid")


class NotificationGroupOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str
    enabled: bool
    member_count: int
    created_at: datetime


class NotificationMemberAddIn(BaseModel):
    person_id: uuid.UUID
    model_config = ConfigDict(extra="forbid")


class NotificationMemberOut(BaseModel):
    """A person on a group's list. What they can be reached on is the recipients
    picker's business (NotificationRecipientOut), not the member's."""
    person_id: uuid.UUID
    display_name: str
    job_title: str | None
    avatar_url: str | None
    email: str | None
    phone: str | None
    has_account: bool
    added_at: datetime


class NotificationGroupDetailOut(NotificationGroupOut):
    members: list[NotificationMemberOut]


class NotificationRecipientOut(BaseModel):
    person_id: uuid.UUID
    display_name: str
    job_title: str | None
    avatar_url: str | None
    email: str | None
    phone: str | None
    has_account: bool
    can_email: bool
    can_text: bool
    can_push: bool
    can_web: bool


class NotificationInboxItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    # The kind's category in the kinds registry; None for a kind it does not
    # list. Filled in by the route: the table has no such column.
    category: str | None = None
    title: str
    body: str
    link: str | None = None
    payload: dict
    created_at: datetime
    read_at: datetime | None = None


class NotificationInboxOut(BaseModel):
    """One page of a person's live inbox. `unread_count` is the person's overall
    unread count, whatever the filters; `total` counts every row matching
    category/unread_only, not only this page; `next_cursor` is null on the
    last page."""

    unread_count: int
    items: list[NotificationInboxItemOut]
    next_cursor: str | None = None
    total: int


# ── notification delivery log + Check delivery (super admin and above) ──

class DeliveryLogEntryOut(BaseModel):
    """One notification_log row with the names it points at. `kind_label` is
    the registry label, or the kind/template itself for one the registry does
    not list. `to_address` and `outbox_status` come from the email_outbox row
    the entry points at: the log row itself never holds an address."""

    id: int
    at: datetime
    event: str
    channel: str
    reason: str | None = None
    kind: str | None = None
    kind_label: str | None = None
    category: str | None = None
    detail: dict
    process: str | None = None
    person_id: uuid.UUID | None = None
    person_name: str | None = None
    notification_id: uuid.UUID | None = None
    notification_title: str | None = None
    notification_link: str | None = None
    outbox_id: uuid.UUID | None = None
    to_address: str | None = None
    outbox_status: str | None = None


class DeliveryLogPageOut(BaseModel):
    """One page of the delivery log, newest first. `total` counts every row
    matching the filters, not only this page; `next_cursor` (the last row's
    id, as text) is null on the last page."""

    rows: list[DeliveryLogEntryOut]
    next_cursor: str | None = None
    total: int


class DeliveryCheckSwitchOut(BaseModel):
    """One of the person's switches for the category: whether it is on, and
    where that comes from (`default`: the company default they follow; `own`:
    they set it; `fixed`: account security, always on)."""

    on: bool
    source: Literal["default", "own", "fixed"]


class DeliveryCheckSwitchesOut(BaseModel):
    """The person's Inbox, Email and Push switches for the category. Email
    and Push need Inbox: each is off whenever Inbox is."""

    inbox: DeliveryCheckSwitchOut
    email: DeliveryCheckSwitchOut
    push: DeliveryCheckSwitchOut


class DeliveryCheckScheduleOut(BaseModel):
    """The person's schedule as the decision reads it: the timezone (the
    reference zone when they set none, or when theirs no longer loads), the
    days they work in week order, quiet hours as "HH:MM" (both null: none),
    and the state right now: open, in quiet hours, or a day off."""

    timezone: str
    days: list[str]
    quiet_start: str | None = None
    quiet_end: str | None = None
    state: Literal["open", "quiet_hours", "inactive_day"]


class WatchViaOut(BaseModel):
    """Whose watch it is: the person's own (`you`), or a group's with its id and name."""
    type: Literal["you", "group"]
    id: uuid.UUID | None = None
    name: str | None = None


class CheckWatchOut(BaseModel):
    """A watch of the person that would hear the kind: `thing` is initiative, site, truck, device
    or everything (which has no id or name), `kinds` the events it names (empty: every event that
    applies) and `via` whose it is."""

    thing: str
    thing_id: uuid.UUID | None
    thing_name: str | None
    kinds: list[str]
    via: WatchViaOut


class DeliveryCheckPushOut(BaseModel):
    """The push answer: `now` (queued for the person's phones) or `not_sent`
    with the reason code. `phones` counts the person's live phones."""

    outcome: Literal["now", "not_sent"]
    reason: str | None = None
    phones: int


class DeliveryCheckOut(BaseModel):
    """What would happen right now if this person got a notification of this
    kind. Nothing is written. `inbox` is notify()'s answer, with the source of
    the Inbox switch behind it and `inbox_reason` saying why a row is not
    written. `outcome` is the email's: sent now (at `send_at`), held for the
    person's summary (due `summary_at`), or not sent (`reason` says why; for
    a held email, the schedule state that holds it). A project plan notice
    follows the plans' own rule (plans/notices.py): its email is `direct`,
    sent when the plan sends it and never held by the schedule.
    `push` is decide_push()'s answer for every kind, plan notices included
    (they are written with notify(), which pushes): `now` or `not_sent` with
    the reason, and the person's live phone count. `push_enabled` is whether
    the server has a push key configured at all.
    `after_summary` marks an email sent now only because it falls in the last
    hour before the person is back online, when that morning's summary has
    already gone. `owner_copy` is the copy that was modeled; `critical`
    whether the kind skips quiet hours, days off and the summary. `watches`
    is null for a kind nobody can watch; for one anyone can, the person's
    watches that would hear it (their own first, then their groups'). Access
    is not asked: whether it reaches them for a particular thing also depends
    on their access to that thing."""

    person_id: uuid.UUID
    person_name: str
    kind: str
    kind_label: str
    category: str
    owner_copy: bool
    active: bool
    has_account: bool
    inbox: Literal["written", "suppressed"]
    inbox_reason: str | None = None
    inbox_source: Literal["default", "own", "fixed"]
    email_enabled: bool
    push_enabled: bool
    critical: bool
    switches: DeliveryCheckSwitchesOut
    schedule: DeliveryCheckScheduleOut
    outcome: Literal["now", "held", "not_sent", "direct"]
    after_summary: bool
    send_at: datetime | None = None
    summary_at: datetime | None = None
    reason: str | None = None
    address: str | None = None
    address_source: str | None = None
    push: DeliveryCheckPushOut
    watches: list[CheckWatchOut] | None = None


class NotificationKindOut(BaseModel):
    """One registered notification kind, for the Check delivery picker.
    `email` is whether it is ever emailed; `critical` whether it skips quiet
    hours, days off and the summary; `locked` whether that is fixed (account
    security is always critical). `watchable` is whether anyone can watch for
    it, `reaches` the kinds of thing they can watch it on, and `everywhere`
    whether an Everything watch may name it."""

    kind: str
    label: str
    category: str
    email: bool
    owner_always: bool
    critical: bool
    locked: bool
    watchable: bool
    everywhere: bool
    reaches: list[str]


class SwitchPair(BaseModel):
    """One category's switches: written to the inbox, emailed, and pushed."""

    inbox: bool
    email: bool
    push: bool = False


class NotificationKindSettingOut(BaseModel):
    """One registered kind in the company settings. `email` is whether it is
    ever emailed; `critical` whether it skips quiet hours, days off and the
    summary; `locked` whether that is fixed (account security is always
    critical, and is not the admin's to change). `watchable` is whether anyone
    can watch for it, `reaches` the kinds of thing they can watch it on (in the
    order to show them), and `everywhere` whether an Everything watch may name
    it."""

    kind: str
    label: str
    category: str
    email: bool
    owner_always: bool
    critical: bool
    locked: bool
    watchable: bool
    everywhere: bool
    reaches: list[str]


class NotificationSettingsOut(BaseModel):
    """The company notification settings. `defaults` holds each configurable
    category's switches (account security has none: it is always on);
    `critical_kinds` the kinds an admin marked critical, in registry order,
    not the always-critical security kinds; `kinds` every registered kind,
    in registry order."""

    defaults: dict[str, SwitchPair]
    critical_kinds: list[str]
    kinds: list[NotificationKindSettingOut]


class NotificationSettingsIn(BaseModel):
    """Partial update: only sent keys change. `defaults` merges per category
    (a category sent replaces both its switches); `critical_kinds` replaces
    the whole list."""

    model_config = ConfigDict(extra="forbid")

    defaults: dict[str, SwitchPair] | None = None
    critical_kinds: list[str] | None = None


# ── notification-group membership requests (self-service + approval) ──

class MembershipRequestOut(BaseModel):
    id: uuid.UUID
    group_id: uuid.UUID
    group_name: str
    person_id: uuid.UUID
    person_name: str
    action: str
    status: str
    note: str
    decided_by_name: str | None = None
    decided_at: datetime | None = None
    decision_note: str
    created_at: datetime


class MembershipRequestCreateIn(BaseModel):
    action: Literal["join", "leave"]
    note: str = ""
    model_config = ConfigDict(extra="forbid")


class MembershipDecisionIn(BaseModel):
    note: str = ""
    model_config = ConfigDict(extra="forbid")


class MyPendingRequestOut(BaseModel):
    id: uuid.UUID
    action: str
    note: str
    created_at: datetime


class MyNotificationGroupOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str
    member_count: int
    is_member: bool
    pending_request: MyPendingRequestOut | None = None


# ── watches (a person's own, and a notification group's) ──

class WatchIn(BaseModel):
    """Watch a thing (`thing` is initiative, site, truck, device, wiki_space or wiki_node, with
    its `id`), or events everywhere (`thing` is "everything", with no id). `kinds` empty means
    every event that applies to a thing; an Everything watch has to name its events, and a wiki
    watch can name none (it hears every page update and comment)."""
    thing: str
    id: uuid.UUID | None = None
    kinds: list[str] = []
    model_config = ConfigDict(extra="forbid")


class WatchKindsIn(BaseModel):
    kinds: list[str]
    model_config = ConfigDict(extra="forbid")


class WatchOut(BaseModel):
    """A watch with what it is on: `thing` is initiative, site, truck, device, wiki_space,
    wiki_node or everything (which has no id, name, label or link). `thing_label` is what the
    portal calls the thing's kind ("Wiki folder" or "Wiki page" for a wiki node, by its row), and
    `link` its page: a portal path, or for a wiki thing the absolute URL of its page in the wiki.
    `kinds` empty means every event that applies (for a wiki thing, every page update and
    comment)."""
    id: uuid.UUID
    thing: str
    thing_id: uuid.UUID | None
    thing_name: str | None
    thing_label: str | None
    link: str | None
    kinds: list[str]
    via: WatchViaOut
    created_at: datetime

    @classmethod
    def from_view(cls, view: "WatchView") -> "WatchOut":
        group = view.group
        return cls(
            id=view.watch.id, thing=view.thing, thing_id=view.thing_id,
            thing_name=view.thing_name, thing_label=view.thing_label, link=view.link,
            kinds=list(view.watch.kinds),
            via=(WatchViaOut(type="you") if group is None
                 else WatchViaOut(type="group", id=group.id, name=group.name)),
            created_at=view.watch.created_at)


class WatchStateOut(BaseModel):
    """Whether the person watches a thing themselves, for the Watch button."""
    watching: bool
    watch_id: uuid.UUID | None
    kinds: list[str]


# ── asset watches (a person's own, on one asset, heard once) ──

class AssetWatchIn(BaseModel):
    """Watch an asset on its own, or on an initiative it is on (`initiative_id`), for its next
    update (`condition` "next_update", with no status) or for a status (`condition` "status",
    with an active asset status key in `status`). The condition is a plain string so that any
    other value answers 422 `invalid_condition`, as the spec's errors say."""
    asset_id: uuid.UUID
    initiative_id: uuid.UUID | None = None
    condition: str
    status: str | None = None
    model_config = ConfigDict(extra="forbid")


class AssetWatchPatch(BaseModel):
    """Change what an asset watch waits for. The watch starts over: a new snapshot, from now."""
    condition: str
    status: str | None = None
    model_config = ConfigDict(extra="forbid")


class AssetWatchOut(BaseModel):
    """An asset watch: the asset by its serial number, else its name, else its id, and the
    initiative it was set on (all three initiative fields null for a watch on the asset itself;
    `initiative_asset_id` is the asset's row there, null once the asset has left). `status` is
    the status a "status" watch waits for. `current_status` is the status the watch reads now:
    the asset's own, or for a watch on an initiative its row's there (null once the row is
    gone). `link` is where the watch was set: the move asset page, or the asset's page for a
    watch on the asset or once the row is gone. `created_at` is when it was set or last
    changed."""
    id: uuid.UUID
    asset_id: uuid.UUID
    asset_name: str
    initiative_id: uuid.UUID | None
    initiative_name: str | None
    initiative_asset_id: uuid.UUID | None
    condition: Literal["next_update", "status"]
    status: str | None
    status_label: str | None
    current_status: str | None
    current_status_label: str | None
    link: str
    created_at: datetime


class AssetWatchStateOut(BaseModel):
    """Whether the person watches an asset in one place (on its own, or on one initiative),
    and the watch, for the Watch button."""
    watching: bool
    watch: AssetWatchOut | None


# ── status rules ─────────────────────────────────────────────────────

class StatusRuleConditionIn(BaseModel):
    field: str
    operator: str
    value: str | None = None


class StatusRuleActionIn(BaseModel):
    action_type: str
    params: dict = {}


class StatusRuleIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    trigger_status: str
    trigger_match_type: str
    priority: int = 10
    enabled: bool = True
    conditions: list[StatusRuleConditionIn] = []
    actions: list[StatusRuleActionIn] = Field(min_length=1)


class StatusRulePatch(BaseModel):
    enabled: bool


class StatusRuleOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str
    trigger_status: str
    trigger_match_type: str
    priority: int
    enabled: bool
    conditions: list[StatusRuleConditionIn]
    actions: list[StatusRuleActionIn]
    # The name of each person and notification group the rule's Notify action chooses, by id:
    # for a viewer who may not list them (the lists need notification permissions). An id that
    # names nobody (a group deleted since) is left out.
    names: dict[str, str] = {}
    created_at: datetime
    updated_at: datetime


class StatusRuleExecutionItem(BaseModel):
    id: int
    rule_id: uuid.UUID | None
    rule_name: str
    processed_scan_id: uuid.UUID | None
    conditions_met: bool
    # What the scan matched and how (engine.match_entry); None on
    # executions logged before the engine recorded it.
    match: dict | None
    actions_applied: list
    error: str | None
    executed_at: datetime
    duration_ms: int
    scanned_value: str | None
    scan_status: str | None
    reprocess_job_id: uuid.UUID | None = None


class ScanReprocessIn(BaseModel):
    initiative_id: uuid.UUID
    mode: Literal["dry_run", "apply"]


class ScanReprocessJobOut(BaseModel):
    id: uuid.UUID
    initiative_id: uuid.UUID
    initiative_name: str
    mode: str
    status: str
    scans_total: int
    scans_done: int
    results: dict | None
    error: str | None
    created_by_name: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class ScanReprocessMoveOut(BaseModel):
    initiative_id: uuid.UUID
    name: str
    status: str
    scans: int


class StatusRuleExecStat(BaseModel):
    rule_id: uuid.UUID
    run_count: int
    met_count: int
    last_run_at: datetime | None
    avg_duration_ms: float | None


# ── devices ──────────────────────────────────────────────────────────

class DeviceRfidReader(BaseModel):
    ip: str
    serial: str | None
    model: str | None
    versions: dict | None
    paired_at: datetime | None


class DeviceItem(BaseModel):
    id: uuid.UUID
    device_type: str
    name: str
    serial: str | None
    mac: str | None
    site_id: uuid.UUID | None
    site_name: str | None
    wan_ip: str | None
    lan_ip: str | None
    model: str | None
    version: str | None
    sub_type: str | None
    current_initiative_id: uuid.UUID | None
    current_initiative_name: str | None
    antennas_connected: int | None
    connection_type: str | None
    scan_status: str | None
    scan_status_label: str | None
    scan_status_color: str | None
    tags_read_24h: int
    vpn_status: str | None
    token_expires_at: datetime | None
    connected_count: int
    uptime_seconds: int | None
    last_seen_at: datetime | None
    raw_info: dict
    registered_at: datetime
    session_person_id: uuid.UUID | None
    session_person_name: str | None
    session_login_method: str | None
    session_started_at: datetime | None
    station_type: str | None = None
    rfid_reader: DeviceRfidReader | None = None
    setup_clear_requested_at: datetime | None = None
    setup_clear_requested_by_name: str | None = None
    # router agent (migration 0087); NULL/False for every other device
    approval_state: str | None = None
    approved_at: datetime | None = None
    approved_by_name: str | None = None
    secret_mismatch: bool = False
    agent_source_ip: str | None = None
    # fixed readers only (derived in routes/devices.py); None for others
    make: str | None = None
    reader_status: Literal["reading", "standby", "offline"] | None = None
    antennas_total: int | None = None


class DeviceSetupOut(BaseModel):
    """What Kiosk Setup stamped on the device (read-only in the portal,
    except the scan type)."""

    initiative_id: uuid.UUID | None
    initiative_name: str | None
    site_id: uuid.UUID | None
    site_name: str | None
    site_role: Literal["source", "destination"] | None
    station_type: str | None
    scan_status: str | None
    scan_status_label: str | None


class ScanTypeOption(BaseModel):
    key: str
    label: str
    color: str | None


class PersonalPersonOut(BaseModel):
    id: uuid.UUID
    display_name: str


class PersonalBiometricOut(BaseModel):
    """`on`: the personal person has a live (unrevoked) key on the device.
    `renews_at`: when its 30 days from the last password sign-in run out
    (null when off); a past date means the next sign-in needs the password."""

    on: bool
    renews_at: datetime | None


class DeviceDetail(DeviceItem):
    """GET /devices/{id}: the list row plus the kiosk config and its sync
    state, the setup and the scan types the portal may pick."""

    config: dict | None
    config_version: int
    config_changed_at: datetime | None
    config_source: Literal["kiosk", "portal"] | None
    config_changed_by_name: str | None
    config_reported_at: datetime | None
    config_applied_version: int | None
    sync_state: Literal["in_sync", "pending", "waiting_first_report"] | None
    setup: DeviceSetupOut
    scan_type_options: list[ScanTypeOption]
    # biometric sign-in: whose personal phone this is, and whether that
    # person's fingerprint key on it is live (null when nobody's)
    personal_person: PersonalPersonOut | None = None
    personal_biometric: PersonalBiometricOut | None = None
    # whether that person's push registration exists on this device
    push_registered: bool = False
    # a Label, RFID or Time Clock station, or any kiosk holding a station
    # key: never anyone's personal phone for push or assignment
    # (biometric.shared_station); enroll, the card and sign-in follow
    # biometric.refuses_sign_in
    shared_station: bool = False
    # a Time Clock station: may enroll and sign its assigned person in by
    # fingerprint
    fingerprint_station: bool = False


class DevicePersonalIn(BaseModel):
    """PUT /devices/{id}/personal: the person, or null to clear."""

    person_id: uuid.UUID | None


class PersonalCandidateOut(BaseModel):
    """GET /devices/{id}/personal-candidates: one person the PUT accepts."""

    person_id: uuid.UUID
    display_name: str
    login_email: str


class BiometricKeyOut(BaseModel):
    """One live biometric sign-in key: the phone it lives on and when its
    30 days from the last password sign-in run out."""

    id: uuid.UUID
    device_id: uuid.UUID
    device_name: str
    security_level: SecurityLevel
    created_at: datetime
    last_used_at: datetime | None
    renews_at: datetime


class DeviceScanTypeIn(BaseModel):
    scan_status: str = Field(min_length=1, max_length=100)


class DeviceConfigHistoryItem(BaseModel):
    at: datetime
    source: Literal["kiosk", "portal"] | None
    version: int | None
    by_name: str | None
    changes: dict


class DevicePatch(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str | None = None
    sub_type: str | None = None
    mac: str | None = None
    lan_ip: str | None = None
    version: str | None = None
    site_id: uuid.UUID | None = None
    current_initiative_id: uuid.UUID | None = None
    scan_status: str | None = None


class DeviceCreate(DevicePatch):
    device_type: str
    name: str = Field(min_length=1)


class DeviceRegisterIn(BaseModel):
    days: int | None = None


_ROUTER_MAC = re.compile(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}")


class RouterDhcpClientIn(BaseModel):
    """One DHCP client in a router report. `mac` is validated by the
    service (a bad lease is skipped, never fatal to the whole report)."""
    mac: str = Field(max_length=64)
    ip: str | None = Field(default=None, max_length=64)
    hostname: str | None = Field(default=None, max_length=255)
    reserved: bool = False
    up: bool = False


class RouterReportIn(BaseModel):
    """POST /router-agent/report — the GL.iNet agent's status report
    (router_agent/basecamp-router.sh, schema_version 1). wan/lan/wifi/
    clients/vpn are stored as reported in raw_info; only the fields the
    API reads are typed. A section the agent failed to collect is null."""
    schema_version: int = Field(ge=1)
    agent_version: str | None = Field(default=None, max_length=32)
    wan_mac: str
    secret: str = Field(pattern=r"^[0-9a-f]{64}$")
    model: str | None = Field(default=None, max_length=64)
    firmware: str | None = Field(default=None, max_length=64)
    hostname: str | None = Field(default=None, max_length=255)
    uptime_seconds: int | None = Field(default=None, ge=0)
    wan: dict | None = None
    lan: dict | None = None
    wifi: list[dict] | None = None
    clients: dict | None = None
    dhcp_clients: list[RouterDhcpClientIn] | None = None
    vpn: list[dict] | None = None

    @field_validator("wan_mac")
    @classmethod
    def _unicast_mac(cls, v: str) -> str:
        mac = v.strip().lower().replace("-", ":")
        if (not _ROUTER_MAC.fullmatch(mac) or int(mac[:2], 16) & 1
                or mac == "00:00:00:00:00:00"):
            raise ValueError("bad_mac")
        return mac


class DeviceLeaseItem(BaseModel):
    id: uuid.UUID
    mac: str
    ip: str | None
    hostname: str | None
    reserved: bool
    up: bool
    last_seen_at: datetime | None


class ClearOfflineKiosksIn(BaseModel):
    """`dry_run` True previews and deletes nothing. False deletes, and `ids`
    names the rows the operator confirmed — every one is re-checked against
    the same rule first, so a kiosk that came back to life is skipped."""
    dry_run: bool = True
    ids: list[uuid.UUID] | None = Field(default=None, max_length=500)


class ClearOfflineKioskItem(BaseModel):
    id: uuid.UUID
    name: str
    sub_type: str | None
    # "unregistered": token_expires_at is NULL. "expired": it is in the past.
    # "registered": it is still valid. Reported for information only —
    # registration does not decide what gets cleared, so any of the three
    # can appear in either list.
    registration: Literal["unregistered", "expired", "registered"]
    last_seen_at: datetime | None


class ClearOfflineKiosksOut(BaseModel):
    """`kiosks` is what WOULD be deleted on a dry run and what WAS deleted on
    a confirm. `skipped` is always empty on a dry run; on a confirm it holds
    ids that no longer match the rule and were therefore left alone.
    `not_found` counts ids from the request that matched no kiosk at all
    (already deleted, the wrong device type, or never existed), so the
    operator's confirmed count reconciles against
    len(kiosks) + len(skipped) + not_found."""
    dry_run: bool
    kiosks: list[ClearOfflineKioskItem]
    skipped: list[ClearOfflineKioskItem]
    not_found: int = 0


# ── kiosk setup ──

class SetupOptionSite(BaseModel):
    id: uuid.UUID
    name: str


class SetupOptionInitiative(BaseModel):
    id: uuid.UUID
    name: str
    status: str
    status_label: str
    client_name: str | None = None
    scheduled_start: str | None = None
    scheduled_end: str | None = None
    source_site: SetupOptionSite | None = None
    destination_site: SetupOptionSite | None = None


class SetupOptionScanType(BaseModel):
    key: str
    label: str
    color: str


class SetupOptionsOut(BaseModel):
    initiatives: list[SetupOptionInitiative]
    scan_types: list[SetupOptionScanType]
    # every active site, for a Time Clock station's no-move Site step
    sites: list[SetupOptionSite]
    # a returned scan type is there only because the caller is a developer
    developer_only_included: bool = False


class KioskReaderIn(BaseModel):
    ip: IPv4Address
    serial: str = Field(min_length=1, max_length=64)
    model: str = Field(min_length=1, max_length=64)
    versions: dict[str, Annotated[str, Field(max_length=64)]] = Field(max_length=10)


class KioskStationKeyIn(BaseModel):
    serial: str = Field(min_length=1, max_length=120)


class KioskStationKeyOut(BaseModel):
    key: str


# a laptop kiosk's station type (devices.station_type; migrations 0105, 0120)
StationType = Literal["label", "rfid", "timeclock", "dock"]


class KioskSetupIn(BaseModel):
    """The move, site and scan type are required (422 bad_initiative /
    bad_site / bad_scan_status) except on a Time Clock station, which takes
    no scan type and an optional move and site."""
    serial: str = Field(min_length=1, max_length=120)
    initiative_id: uuid.UUID | None = None
    site_id: uuid.UUID | None = None
    scan_status: str | None = Field(default=None, min_length=1)
    station_type: StationType | None = None
    reader: KioskReaderIn | None = None


class KioskSetupOut(BaseModel):
    device_id: uuid.UUID
    initiative_id: uuid.UUID | None
    initiative_name: str | None
    site_id: uuid.UUID | None
    site_name: str | None
    # "other": a Time Clock station's site with no move
    site_role: Literal["source", "destination", "other"] | None
    scan_status: str | None
    scan_status_label: str | None


class KioskSetupClearIn(BaseModel):
    serial: str = Field(min_length=1, max_length=120)


class KioskSetupClearOut(BaseModel):
    device_id: uuid.UUID


# ── kiosk local-data sync ──

class KioskAssetOut(BaseModel):
    """One roster asset as the kiosk caches it. `label` is the full label
    placeholder map for this asset on this move (the same values the label
    generator writes), so a kiosk can render a label offline.

    `container_id` is the crate this asset is packed in, or None
    (`container_assets.asset_id` is UNIQUE, so there is at most one). The
    Trucks screen needs it: trucks carry containers, so an asset someone
    scans there has to resolve to its crate before anything can be loaded,
    and that lookup must not cost a round trip."""

    id: uuid.UUID
    asset_id: str            # Asset.legacy_id, the human Asset ID ("" if unset)
    legacy_id: int | None = None
    name: str | None = None
    rfid: str | None = None
    serial_number: str | None = None
    make: str | None = None
    model: str | None = None
    make_model: str
    container_id: uuid.UUID | None = None
    # The move roster row's own fields, each kept separate (the label map
    # only carries the combined position-or-rack "raw" values). RUs are the
    # stored number as text ("14", "14.5"), without the label's "U" prefix.
    source_rack: str | None = None
    source_ru: str | None = None
    source_ru_raw: str | None = None        # str(Decimal), e.g. "14.50"
    source_position: str | None = None
    source_pod: str | None = None
    destination_rack: str | None = None
    destination_ru: str | None = None
    destination_ru_raw: str | None = None
    destination_position: str | None = None
    destination_pod: str | None = None
    priority_wave: str | None = None
    disposition: str | None = None
    # The label builder's fields (labels/fields.py `field_values` reads
    # them; labels/generate/payloads.py `asset_payload` builds every field
    # above and below except `label`). Statuses come with their label.
    pod_number: str | None = None
    asset_status: str | None = None
    asset_status_label: str | None = None
    has_rails: bool | None = None
    location_detail: str | None = None
    owner: str | None = None
    # The roster's cable_info parsed: the importer's JSON {"data_1".."data_6",
    # "mgmt_1", "mgmt_2"} as is, free text as {"text": ...}, None when blank.
    cable_info: dict[str, Any] | None = None
    vendor_involved: bool | None = None
    roster_status: str | None = None
    roster_status_label: str | None = None
    # the uploaded From-To row, headers verbatim, cut down to the columns
    # the move's active templates place (`ft:<header>`); None when none
    raw_ft: dict[str, Any] | None = None
    label: dict[str, str]


class KioskLabelContextOut(BaseModel):
    """The move-level inputs an edge needs to rebuild each asset's label
    values (labels/label_values.py `LabelMove`, labels/fields.py
    `field_values`) plus the active catalog keys."""
    move_name: str | None = None
    move_code: str | None = None
    move_day: date | None = None
    source_site: str | None = None
    source_site_code: str | None = None
    destination_site: str | None = None
    destination_site_code: str | None = None
    catalog_keys: list[str]


class KioskAssetsSyncOut(BaseModel):
    initiative_id: uuid.UUID
    initiative_name: str
    generated_at: datetime
    assets: list[KioskAssetOut]
    label_context: KioskLabelContextOut | None = None


class KioskClientAssetOut(BaseModel):
    """One asset of the selected move's client that is not on the selected
    move: just enough to say what it is (make/model from its asset model)
    and which move it belongs to (rfid sighting). An asset on another move
    appears once per move; an asset on no move at all appears once with
    null initiative_id/initiative_name."""
    id: uuid.UUID
    asset_id: str
    name: str | None
    rfid: str | None
    serial_number: str | None
    make: str | None = None
    model: str | None = None
    initiative_id: uuid.UUID | None = None
    initiative_name: str | None = None


class KioskClientAssetsSyncOut(BaseModel):
    initiative_id: uuid.UUID
    client_id: uuid.UUID | None
    generated_at: datetime
    assets: list[KioskClientAssetOut]


class KioskPersonOut(BaseModel):
    """One cached person. The name parts ride along with display_name so
    the kiosk can match a typed name in any order ("tina t", "timeclock
    tina") without re-splitting a formatted string."""

    id: uuid.UUID
    display_name: str
    first_name: str
    last_name: str
    preferred_name: str | None = None
    rfid_tag: str | None = None
    badge_uid: uuid.UUID               # what a printed badge's QR code carries
    job_title: str | None = None
    external_id: str | None = None     # shown as "Employee ID"
    is_worker: bool
    has_account: bool


class KioskPeopleSyncOut(BaseModel):
    generated_at: datetime
    people: list[KioskPersonOut]


# ── kiosk scan ingest ──

class KioskScanIn(BaseModel):
    """One scan the kiosk already matched against its local copy of the
    move. `asset_id` is that local match — informational only: the
    server's own scan-matching worker re-matches `scanned_value` from
    scratch, so a stale local database can never mis-attribute a scan.
    `site_id` / `initiative_id` / `scan_status` are per-scan overrides;
    left out, each falls back to the kiosk Device's own setup."""

    client_scan_id: uuid.UUID
    scanned_value: str = Field(min_length=1, max_length=200)
    scan_type: Literal["rfid", "barcode"]
    scanned_at: datetime
    asset_id: uuid.UUID | None = None
    site_id: uuid.UUID | None = None
    initiative_id: uuid.UUID | None = None
    scan_status: str | None = Field(default=None, max_length=120)
    off_move: bool = False

    @field_validator("scanned_value")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("blank")
        return v


class KioskScanBatchIn(BaseModel):
    serial: str = Field(min_length=1, max_length=120)
    scans: list[KioskScanIn] = Field(min_length=1, max_length=100)


class KioskStationScanBatchIn(BaseModel):
    """A station-key upload: at most 50 scans per batch."""

    serial: str = Field(min_length=1, max_length=120)
    scans: list[KioskScanIn] = Field(min_length=1, max_length=50)


class KioskScanRejected(BaseModel):
    client_scan_id: uuid.UUID
    code: Literal["bad_site", "bad_initiative", "bad_status", "bad_scan_type",
                  "move_locked", "move_inactive"]


class KioskScanBatchOut(BaseModel):
    accepted: list[uuid.UUID]
    rejected: list[KioskScanRejected]


class KioskStationScanBatchOut(KioskScanBatchOut):
    clear_setup: uuid.UUID | None = None


class KioskStationHeartbeatIn(BaseModel):
    """An RFID or Dock Station's telemetry beat under its station key. `reader` is
    deliberately loose: validated by KioskReaderReport inside the route so a
    bad one never fails the beat."""

    serial: str = Field(min_length=1, max_length=120)
    version: str | None = Field(default=None, max_length=40)
    reader: dict[str, Any] | None = None
    # kiosk settings sync, exactly as on HeartbeatIn
    config: dict[str, Any] | None = None
    config_changed_at: datetime | None = None
    config_applied_version: int | None = Field(default=None, ge=0)

    @field_validator("config")
    @classmethod
    def _config_bounded(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        return _kiosk_config_bounded(v)


class KioskSoundOut(BaseModel):
    """An uploaded kiosk sound; configs name it by `id`."""

    id: uuid.UUID
    name: str
    content_type: str
    size: int


class KioskSoundItem(KioskSoundOut):
    """GET /kiosk-sounds row; `in_use` when any device config names it."""

    created_at: datetime
    uploaded_by_name: str | None
    in_use: bool


class KioskStationHeartbeatOut(KioskConfigReplyMixin):
    registration: Literal["ok", "soon", "expired", "none"]
    token_expires_at: datetime | None
    clear_setup: uuid.UUID | None = None


# ── kiosk printer maintenance ──

class KioskPrinterEventIn(BaseModel):
    """One piece of printer maintenance a kiosk performed over WebUSB.
    `event` is an enum with a single member today (`factory_reset`) so
    later maintenance events — a head cleaning, a firmware push — become
    another member here rather than another endpoint.

    `printer_model` / `printer_firmware` are whatever `~HI` reported and
    are null when the printer was never identified; `failed_step` and
    `error` describe a run that did not finish, and are null for one that
    did. `error` is a message meant for a human, capped so a runaway
    device string cannot bloat the audit log."""

    serial: str = Field(min_length=1, max_length=120)
    event: Literal["factory_reset"]
    outcome: Literal["completed", "failed"]
    printer_model: str | None = Field(default=None, max_length=120)
    printer_firmware: str | None = Field(default=None, max_length=120)
    calibrated: bool = False
    failed_step: str | None = Field(default=None, max_length=60)
    error: str | None = Field(default=None, max_length=500)


# ── kiosk RFID enroll ──

class KioskRfidEnrollIn(BaseModel):
    """One tag the kiosk's RFID Enroll screen just read for an asset it
    already found by serial or asset ID.

    `rfid_tag` is whatever the reader produced: the server strips
    whitespace, upper-cases, and left-pads it with zeros to the house's
    24-character stored format itself (422 `bad_rfid` /
    `rfid_too_long`), so a kiosk that normalizes differently — or not at
    all — can never write a tag in another shape. The field is capped
    generously here so the endpoint's own codes, not a schema error,
    explain a too-long tag.

    `scan_status` is the checkpoint the enrollment scan records (the
    Admin tab's "RFID Enroll checkpoint"); `site_id` / `initiative_id`
    come from Kiosk Setup and fall back to the Device's own setup.
    `client_scan_id` makes the scan idempotent, exactly as it does for
    /kiosk/scans. It does not guard the tag write itself."""

    serial: str = Field(min_length=1, max_length=120)
    rfid_tag: str = Field(min_length=1, max_length=200)
    scan_status: str = Field(min_length=1, max_length=120)
    client_scan_id: uuid.UUID
    site_id: uuid.UUID | None = None
    initiative_id: uuid.UUID | None = None


class KioskRfidEnrollOut(BaseModel):
    """The tagged asset as the kiosk should now show it. `rfid_tag` is
    the stored (padded) value — the kiosk trims it for display the same
    way the portal's lists do. `already_had_tag` says this asset was
    already carrying exactly this tag, so nothing changed but the scan."""

    asset_id: uuid.UUID
    asset_name: str | None = None
    asset_tag: str          # the human Asset ID (Asset.legacy_id), "" if unset
    serial_number: str | None = None
    rfid_tag: str
    already_had_tag: bool


class KioskAssetLookupMatch(BaseModel):
    """One device a kiosk Asset Lookup found. `asset_tag` is the human
    Asset ID (Asset.legacy_id) as text, "" if unset; `matched` names the
    keys the typed value hit, in the order asset tag, serial, RFID (or
    just "name" for a part-name hit)."""

    id: uuid.UUID
    name: str | None = None
    asset_tag: str
    serial_number: str | None = None
    matched: list[Literal["asset_tag", "serial", "rfid", "name"]]


class KioskAssetLookupOut(BaseModel):
    """`truncated`: more devices matched than the 25 returned."""

    matches: list[KioskAssetLookupMatch]
    truncated: bool = False


class KioskAssetEndOut(BaseModel):
    """One end of a move for a device: where it is coming from or going to."""

    site_name: str | None = None
    pod: str | None = None
    rack: str | None = None
    ru: str | None = None
    position: str | None = None


class KioskAssetRouteOut(BaseModel):
    initiative_id: uuid.UUID
    initiative_name: str
    source: KioskAssetEndOut
    destination: KioskAssetEndOut


class KioskAssetMoveOut(BaseModel):
    """A move the device is on, with the move's own status."""

    initiative_id: uuid.UUID
    initiative_name: str
    status: str
    status_label: str
    status_color: str


class KioskAssetFullOut(BaseModel):
    """Admin-only part of the details card (rank 60 and above)."""

    status: str
    status_label: str
    status_color: str
    moves: list[KioskAssetMoveOut]
    container_name: str | None = None
    truck_name: str | None = None
    location_detail: str = ""


class KioskAssetDetailOut(BaseModel):
    """The kiosk Asset Lookup details card. `rfid` is the stored, padded
    tag; `full` is null below admin."""

    id: uuid.UUID
    name: str | None = None
    make: str | None = None
    model: str | None = None
    make_model: str
    asset_tag: str
    serial_number: str | None = None
    rfid: str | None = None
    routes: list[KioskAssetRouteOut]
    full: KioskAssetFullOut | None = None


# ── kiosk timeclock ──

class KioskTimeclockPerson(BaseModel):
    """Who the kiosk is punching, as the timeclock screen shows them —
    avatar included, so a worker recognizes themselves at a glance."""

    id: uuid.UUID
    display_name: str
    first_name: str
    last_name: str
    preferred_name: str | None = None
    avatar_url: str | None = None      # presigned, short-lived; None without an avatar
    rfid_tag: str | None = None
    job_title: str | None = None
    external_id: str | None = None     # shown as "Employee ID"


class KioskTimeclockEntry(BaseModel):
    """The open entry, so the kiosk can show how long they have been on
    the clock (now - started_at) and against which move and site."""

    id: uuid.UUID
    started_at: datetime
    initiative_id: uuid.UUID | None = None
    initiative_name: str | None = None
    site_id: uuid.UUID | None = None
    site_name: str | None = None


class KioskTimeclockLastEntry(BaseModel):
    """The entry a clock-out just closed — enough for "Clocked out after
    3h 12m" without a second round trip."""

    id: uuid.UUID
    started_at: datetime
    ended_at: datetime
    minutes: int


class KioskTimeclockTodayEntry(BaseModel):
    """One entry's share of today, for the Clock Out screen's list of
    today's punches. `minutes` is clipped to today and net of break when
    the shift started today; `clock_out_at` is None while still open."""

    clock_in_at: datetime
    clock_out_at: datetime | None = None
    minutes: int


class KioskLearningItem(BaseModel):
    """One document the worker still has to sign: `required` by the move
    (or the general set), or an `extra` a manager added by hand."""

    title: str
    kind: Literal["required", "extra"]


class KioskLearningBlock(BaseModel):
    """What the worker still owes for the station's move (the general set
    when it has none). `link_email`: they have an address "Email me the
    link" can reach."""

    outstanding: list[KioskLearningItem]
    link_email: bool


class KioskTimeclockStatusOut(BaseModel):
    person: KioskTimeclockPerson
    clocked_in: bool
    entry: KioskTimeclockEntry | None = None
    last_entry: KioskTimeclockLastEntry | None = None
    # "You've been working for 7h 24m today" — today is local to the
    # kiosk's site (UTC without one), oldest punch first
    today_minutes: int = 0
    today_entries: list[KioskTimeclockTodayEntry] = []
    # on the status reads only (null on punch replies, and whenever nothing
    # is outstanding or a "day" override covers today): the kiosk warns
    # before a clock-in, the server never refuses one
    learning: KioskLearningBlock | None = None


# ── kiosk containers (pack / unpack) ──

class KioskContainerOut(BaseModel):
    """One of the move's containers as the kiosk caches it — enough to
    recognize a scanned container (RFID tag, label tag, name) and to show
    its header card (type, status, site) without a round trip.
    `asset_count` is the count at sync time; the Containers screen keeps
    its own live count from there."""

    id: uuid.UUID
    name: str
    legacy_id: int | None = None     # the human Container ID a label prints
    rfid_tag: str | None = None
    label_tag: str | None = None
    container_type: str | None = None
    container_type_label: str | None = None
    status: str
    status_label: str
    site_id: uuid.UUID | None = None
    site_name: str | None = None
    asset_count: int


class KioskContainersSyncOut(BaseModel):
    initiative_id: uuid.UUID
    generated_at: datetime
    containers: list[KioskContainerOut]


class KioskLabelTemplateOut(BaseModel):
    """One label template the kiosk keeps for its move, with everything it
    needs to fill in and print a label offline. `code` is printer code with
    its {placeholder} tokens intact: a `code` template's stored code as is,
    a `design` template converted on the server at its own size and DPI.
    When a design can't convert, `code` is "" and `error` says why; the
    template is still listed. `reasons` is the sorted set of rules that
    picked it: destination_site, source_site, front, generic, container,
    fallback. `width_in`/`height_in`/`dots` come from the size and DPI
    vocabulary (None when the key has no vocabulary row).
    `move_site_names` names only the move's own origin/destination sites
    the template is linked to; links to other sites are never named.
    `family` is the name without its trailing DPI marker ("Generic Rack and
    RU - 203DPI" → "Generic Rack and RU"): the DPI versions of one template
    share it, and a kiosk picks the one whose `dpi_key` matches its printer."""

    id: uuid.UUID
    name: str
    family: str
    label_type: str
    size_key: str
    dpi_key: str
    language_key: str
    version: int
    updated_at: datetime
    move_site_names: list[str]
    reasons: list[str]
    code: str
    generation_rules: dict
    width_in: float | None = None
    height_in: float | None = None
    dots: int | None = None
    error: str | None = None
    # `kind` is "code" or "design"; `design` is the stored design JSON for a
    # design template (the edge compiles it), else None. `scope` is how the
    # template's site links relate to this move (labels/pick.py's Scope).
    kind: str = "code"
    design: dict | None = None
    scope: Literal["destination", "source", "both", "global", "other"] = "global"
    # the design's schema (1 for code): an edge that knows a lower one
    # reports the template unsupported. A label builder child arrives as
    # schema 2 with `code` "" (the edge renders its design) and its
    # parent's name as `family`; sample values never come down.
    schema_version: int = 1


class KioskLabelTemplatesSyncOut(BaseModel):
    initiative_id: uuid.UUID
    generated_at: datetime
    templates: list[KioskLabelTemplateOut]


class KioskLabelFontOut(BaseModel):
    """A font-library font the move's label templates reference. `name` is
    its printer object name (`NAME.TTF` on E:); `size` is in bytes. A
    `resident` font is built into the printer: the station checks it is
    there and never installs it (its content route refuses it)."""
    id: uuid.UUID
    name: str
    size: int
    resident: bool = False


class KioskLabelFontsOut(BaseModel):
    """GET /kiosk/labels/fonts: the move's referenced fonts that are in
    the library, plus `missing`: referenced names the library lacks."""
    fonts: list[KioskLabelFontOut]
    missing: list[str]


class KioskTestRenderIn(BaseModel):
    initiative_id: uuid.UUID
    template_id: uuid.UUID
    dpi_key: str = Field(min_length=1, max_length=40)


class KioskTestRenderOut(BaseModel):
    """One mock-data test label, rendered by the portal's render_label."""
    zpl: str
    template_name: str


class KioskContainerAssetIn(BaseModel):
    """One asset the kiosk just scanned into (or out of) a container.

    `action` is what the Pack / Unpack toggle was set to. `scanned_value`
    and `scan_type` describe the physical scan exactly as /kiosk/scans
    records it — the value the kiosk matched on, and whether it came off
    a reader or a barcode. `asset_id` is the kiosk's own local match; the
    server acts on it (membership is relational state, not something the
    scan matcher can decide), but the raw scan still carries
    `scanned_value` for the matcher to resolve independently.

    `scan_status` is the checkpoint the pack/unpack scan records (the
    Admin tab's "Container pack/unpack checkpoint"); `site_id` /
    `initiative_id` come from Kiosk Setup and fall back to the Device's
    own setup. `client_scan_id` makes the scan idempotent, exactly as it
    does for /kiosk/scans. It does not guard the pack/unpack itself."""

    serial: str = Field(min_length=1, max_length=120)
    asset_id: uuid.UUID
    action: Literal["pack", "unpack"]
    scanned_value: str = Field(min_length=1, max_length=200)
    scan_type: Literal["rfid", "barcode"]
    scan_status: str = Field(min_length=1, max_length=120)
    client_scan_id: uuid.UUID
    site_id: uuid.UUID | None = None
    initiative_id: uuid.UUID | None = None


class KioskContainerRef(BaseModel):
    """A container named in a result — the one packed into, or the one an
    asset was moved out of / is actually in."""

    id: uuid.UUID
    name: str


class KioskContainerStateOut(KioskContainerRef):
    asset_count: int


class KioskContainerAssetRow(BaseModel):
    """The asset a pack/unpack acted on, for the session list."""

    id: uuid.UUID
    name: str | None = None
    asset_tag: str          # the human Asset ID (Asset.legacy_id), "" if unset
    serial_number: str | None = None
    rfid: str | None = None


class KioskContainerAssetOut(BaseModel):
    """What the Containers screen shows after a scan: the container with
    its fresh count, the asset as the portal holds it, and — when the
    unique membership constraint made a pack a move — the container it
    came out of. `already_there` means the asset was already in THIS
    container, so only the scan was recorded."""

    container: KioskContainerStateOut
    asset: KioskContainerAssetRow
    action: Literal["pack", "unpack"]
    moved_from: KioskContainerRef | None = None
    already_there: bool = False


class KioskDockPassIn(BaseModel):
    """One closed Dock Station pass, sent under the station key: the asset
    ids the laptop matched in it, to pack into its one crate.

    `pass_id` is the laptop's own id for the pass; a retried send with the
    same id gets the first answer back. `closed_at` is when the pass closed,
    already corrected to server time by the laptop (a naive value is read
    as UTC); no membership newer than it is overwritten."""

    serial: str = Field(min_length=1, max_length=120)
    pass_id: uuid.UUID
    container_id: uuid.UUID
    closed_at: datetime
    asset_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)


class KioskDockPassAssetOut(BaseModel):
    """What a pass did with one asset. `moved_from` is set for `moved`;
    `reason` for `refused`."""

    asset_id: uuid.UUID
    result: Literal["packed", "moved", "already_there", "refused"]
    moved_from: KioskContainerRef | None = None
    reason: Literal["asset_not_found", "not_on_move", "changed_since_pass"] | None = None


class KioskDockPassOut(BaseModel):
    """The answer to one pass, per asset in the order sent (each id once).
    `replayed` means the pass id was already done and this is the stored
    answer; `clear_setup` is the device's pending Clear Setup id, as on the
    station heartbeat."""

    pass_id: uuid.UUID
    container: KioskContainerRef
    assets: list[KioskDockPassAssetOut]
    replayed: bool = False
    clear_setup: uuid.UUID | None = None


# ── kiosk trucks (load / unload) ──

class KioskTruckOut(BaseModel):
    """One of the move's trucks as the kiosk caches it. Trucks carry no
    RFID tag, so nothing here is a scannable key — this is what the
    Trucks screen's card picker shows (name, load number, status, driver,
    the route) and filters on (name or load number).

    `container_count` is the count at sync time; the screen keeps its own
    live count from there, and every load/unload answer carries a fresh
    one."""

    id: uuid.UUID
    name: str
    load_number: str | None = None
    status: str
    status_label: str
    driver_name: str | None = None
    start_site_id: uuid.UUID | None = None
    start_site_name: str | None = None
    end_site_id: uuid.UUID | None = None
    end_site_name: str | None = None
    container_count: int


class KioskTrucksSyncOut(BaseModel):
    initiative_id: uuid.UUID
    generated_at: datetime
    trucks: list[KioskTruckOut]


class KioskTruckContainerIn(BaseModel):
    """One container the kiosk just scanned onto (or off) a truck.

    Trucks carry CONTAINERS, not assets — there is no asset-to-truck link —
    and a container is on one truck at most (`truck_containers.container_id`
    is unique), so loading it takes it off any other. When the operator
    scans an asset, the kiosk resolves it to the container it is packed in
    and sends THAT container's id; `scanned_value` still carries what was
    physically read, so the scan record is honest about it.

    `scan_status` is the checkpoint the load/unload scan records (the
    Admin tab's "Truck load/unload checkpoint"); `site_id` /
    `initiative_id` come from Kiosk Setup and fall back to the Device's
    own setup. `client_scan_id` makes the scan idempotent, exactly as it
    does for /kiosk/scans. It does not guard the load/unload itself."""

    serial: str = Field(min_length=1, max_length=120)
    container_id: uuid.UUID
    action: Literal["load", "unload"]
    scanned_value: str = Field(min_length=1, max_length=200)
    scan_type: str = Field(min_length=1, max_length=120)
    scan_status: str = Field(min_length=1, max_length=120)
    client_scan_id: uuid.UUID
    site_id: uuid.UUID | None = None
    initiative_id: uuid.UUID | None = None


class KioskTruckRef(BaseModel):
    """A truck named in a result — the one loaded, or the one a container
    was moved off / is actually on."""

    id: uuid.UUID
    name: str


class KioskTruckStateOut(KioskTruckRef):
    container_count: int


class KioskTruckContainerRow(BaseModel):
    """The container a load/unload acted on, for the session list."""

    id: uuid.UUID
    name: str
    asset_count: int


class KioskTruckContainerOut(BaseModel):
    """What the Trucks screen shows after a scan: the truck with its fresh
    count, the container as the portal holds it, and — when the container
    was already riding another truck — the truck it came off.
    `already_there` means the container was already on THIS truck, so only
    the scan was recorded."""

    truck: KioskTruckStateOut
    container: KioskTruckContainerRow
    action: Literal["load", "unload"]
    moved_from: KioskTruckRef | None = None
    already_there: bool = False


class KioskClockInIn(BaseModel):
    """`site_id` / `initiative_id` left out fall back to the kiosk
    Device's own setup. There is deliberately no `at`: the kiosk has no
    offline queue (see the spec), so it never needs to back-date a punch,
    and `kiosk:view` includes the worker role, which holds no `time`
    grants — an unbounded `at` would let a worker post a fabricated
    back-dated clock-in straight into the approval queue, bypassing the
    portal's own `time:change` + `adjust_reason` gate on edits. Every
    kiosk punch is stamped `datetime.now(UTC)`; back-dating stays a
    portal action."""

    serial: str = Field(min_length=1, max_length=120)
    person_id: uuid.UUID
    site_id: uuid.UUID | None = None
    initiative_id: uuid.UUID | None = None
    # The kiosk's own IANA zone: "today" falls back to it when the site
    # has none (see `timeclock.site_zone`).
    tz: str | None = Field(None, max_length=64)
    # the admin override this punch was let through on (learning-override):
    # that person's, made on this kiosk, today, not yet used. Any JSON
    # value: anything else (malformed, not a string, someone else's,
    # used) never refuses the punch, it is only recorded on the audit
    learning_override_id: Any = None


class KioskClockOutIn(BaseModel):
    """No `at` either, for the same reason as `KioskClockInIn` — see
    there."""

    serial: str = Field(min_length=1, max_length=120)
    person_id: uuid.UUID
    tz: str | None = Field(None, max_length=64)   # as KioskClockInIn


class KioskStationClockIn(BaseModel):
    """A Time Clock station's punch under its station key, for both
    clock-in and clock-out. No site or move: a station punch always uses
    the device's own setup. No `at`, for the same reason as
    `KioskClockInIn`."""

    serial: str = Field(min_length=1, max_length=120)
    person_id: uuid.UUID
    tz: str | None = Field(None, max_length=64)   # as KioskClockInIn
    # clock-in only, as KioskClockInIn (clock-out ignores it)
    learning_override_id: Any = None


class KioskLearningLinkIn(BaseModel):
    """"Email me the link" at the time clock. `tz` as on the punches (the
    local day a "day" override covers)."""

    serial: str = Field(min_length=1, max_length=120)
    person_id: uuid.UUID
    tz: str | None = Field(None, max_length=64)


class KioskLearningLinkOut(BaseModel):
    # false: nothing the station would warn about, no address, or one
    # already sent this minute
    sent: bool


class KioskLearningOverrideIn(BaseModel):
    """An admin (rank 60+) lets a worker with unsigned learning punch
    anyway. The admin's credentials are checked like /auth/login's and no
    session is opened. `scope` "day" also stops the warning for that person
    at that site for the rest of the local day; `tz` is the kiosk's own
    zone, as on the punches. `other` needs `reason_text`."""

    serial: str = Field(min_length=1, max_length=120)
    person_id: uuid.UUID
    admin_email: EmailStr
    admin_password: str = Field(min_length=1, max_length=1024)
    totp_code: str | None = Field(None, max_length=64)
    reason: Literal["signing_on_break", "signed_on_paper", "no_phone", "other"]
    reason_text: str | None = Field(None, max_length=500)
    scope: Literal["punch", "day"]
    tz: str | None = Field(None, max_length=64)


class KioskLearningOverrideOut(BaseModel):
    override_id: uuid.UUID


# ── kiosk rolodex ──

class KioskRolodexCompany(BaseModel):
    """A worker's company (partner): on a row, and as a picker option."""

    id: uuid.UUID
    name: str


class KioskRolodexWorkerOut(BaseModel):
    """One Rolodex row. The apps cache the list offline, so it carries no
    email or phone (the /kiosk/sync/people privacy rule); those load with
    the worker page. `photo_url` is presigned and short-lived; the apps
    cache photo bytes by `person_id` + `photo_version`, never by URL."""

    person_id: uuid.UUID
    first_name: str
    last_name: str
    preferred_name: str | None = None
    display_name: str                      # preferred or first name + last name
    job_title: str | None = None
    company: KioskRolodexCompany | None = None
    trade: str | None = None
    level: str | None = None
    level_color: str | None = None         # None for an unleveled worker
    status: str
    status_label: str
    status_color: str | None = None
    has_photo: bool
    photo_url: str | None = None           # presigned, short-lived; None without a photo
    photo_version: str | None = None       # changes with every new photo; None without one
    rfid_enrolled: bool
    has_account: bool                      # holds a portal login


class KioskRolodexListOut(BaseModel):
    generated_at: datetime
    workers: list[KioskRolodexWorkerOut]


class KioskRolodexJobItem(BaseModel):
    """One of the worker page's "Previous jobs": an initiative the worker
    was added to, from the portal's worker history
    (`worker_edits.initiative_history`) minus the internal `rating` and the
    work type's color. Labels and colors are the vocabulary's (an unmapped
    key reads as itself, in slate)."""

    initiative_id: uuid.UUID
    initiative_name: str
    type_label: str | None = None
    type_color: str | None = None
    status_label: str
    status_color: str
    work_type_label: str | None = None     # None when the worker has no work type on it
    site_worked_name: str | None = None    # None when no site worked was recorded
    added_at: datetime                     # when the worker was added to the initiative


class KioskRolodexWorkerDetailOut(KioskRolodexWorkerOut):
    """The worker page: the row plus contact details and what the signed-in
    admin may change, so the apps disable a control instead of showing a
    403. `edit_block_reason` is `rank_too_low` when the target has a
    portal login the admin can't touch (`can_touch_rank`), never on the
    admin's own row; `status_block_reason` is `self` on the admin's own
    row, else `rank_too_low` for a target the admin can't touch
    (`can_touch_rank`). `jobs` is the worker's "Previous jobs", newest
    first, at most the latest 50 (added 2026-10-22; an older app ignores
    it); `jobs_total` is how many there are in all (added 2026-10-23), so
    the apps can say "Showing the latest 50 of N jobs." under the list."""

    email: str | None = None
    phone: str | None = None
    external_id: str | None = None         # Employee ID; the Android app no longer shows it (iOS still does)
    status_note: str | None = None
    can_edit: bool
    can_change_status: bool
    edit_block_reason: Literal["rank_too_low"] | None = None
    status_block_reason: Literal["self", "rank_too_low"] | None = None
    jobs: list[KioskRolodexJobItem] = []
    jobs_total: int = 0
    # Travel (added 2026-11-04, migration 0118): on the worker page only,
    # never the list row, which the apps cache offline and restrictions can
    # be personal. `will_travel` null = not set; false = No. An older app
    # ignores all three.
    will_travel: bool | None = None
    travel_region: str | None = None
    travel_restrictions: str | None = None


class KioskRolodexLevelOut(BaseModel):
    level: str
    title: str
    color: str


class KioskRolodexStatusOut(BaseModel):
    key: str
    label: str
    color: str


class KioskRolodexOptionsOut(BaseModel):
    """What the worker page's pickers offer: the level scale in rank
    order, the active worker statuses in their sort order, and the
    non-archived partners in natural order."""

    levels: list[KioskRolodexLevelOut]
    statuses: list[KioskRolodexStatusOut]
    partners: list[KioskRolodexCompany]


def _blank_to_none(v: Any) -> Any:
    """Strip a string; an all-blank one means "none" (cleared on a PATCH),
    so a stray space never becomes a preferred name or a job title."""
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


# A worker's first or last name: stripped, never blank.
RolodexName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
# An optional free-text field: stripped, blank → None.
RolodexText = Annotated[str | None, BeforeValidator(_blank_to_none)]
RolodexEmail = Annotated[EmailStr | None, BeforeValidator(_blank_to_none)]


class KioskRolodexDuplicatesIn(BaseModel):
    """The New worker form's names and contact details, checked against
    everyone already in the portal before the photo step. In the body so
    names never land in a URL. The email is a plain string here: a typo
    simply matches nothing (the create call validates it)."""

    model_config = ConfigDict(extra="forbid")

    first_name: RolodexName
    last_name: RolodexName
    preferred_name: RolodexText = None
    email: RolodexText = None
    phone: RolodexText = None


class KioskRolodexMatchOut(BaseModel):
    """A person who may already be the worker being added. `is_worker` is
    false for staff, portal users and client contacts (the kiosk never
    grants roles, so the app offers no Open for them). `matched_on` lists
    every way they matched, in the order name, email, phone."""

    person_id: uuid.UUID
    display_name: str
    job_title: str | None = None
    company: str | None = None             # their worker company's name
    is_worker: bool
    has_account: bool
    photo_url: str | None = None           # presigned, short-lived
    photo_version: str | None = None
    matched_on: list[Literal["name", "email", "phone"]]


class KioskRolodexDuplicatesOut(BaseModel):
    matches: list[KioskRolodexMatchOut]


class KioskRolodexCreateIn(BaseModel):
    """New worker. Status starts Active (changed later on the worker page).
    `allow_duplicate` answers a 409 `possible_duplicate`; it never lets an
    email be reused. `photo_skipped` is sent only after the admin
    confirmed "Create without photo", and lands in the audit row."""

    model_config = ConfigDict(extra="forbid")

    first_name: RolodexName
    last_name: RolodexName
    preferred_name: RolodexText = None
    job_title: RolodexText = None
    phone: RolodexText = None
    email: RolodexEmail = None
    partner_id: uuid.UUID | None = None
    trade: RolodexText = None
    level: RolodexText = None
    allow_duplicate: bool = False
    photo_skipped: bool = False


class KioskRolodexPatchIn(BaseModel):
    """A worker page save: only the changed fields. Absent = unchanged;
    null (or a blank string) clears; null on first or last name is 422
    `first_name_required` / `last_name_required`. Employee ID and RFID tag
    are read-only on the kiosk, so they aren't accepted."""

    model_config = ConfigDict(extra="forbid")

    first_name: RolodexName | None = None
    last_name: RolodexName | None = None
    preferred_name: RolodexText = None
    job_title: RolodexText = None
    phone: RolodexText = None
    email: RolodexEmail = None
    partner_id: uuid.UUID | None = None
    trade: RolodexText = None
    level: RolodexText = None
    # vocabulary, validated against status_values like WorkerProfileIn
    status: str | None = None
    status_note: RolodexText = None
    # null clears Will travel back to "not set"; false is a real answer
    will_travel: bool | None = None
    travel_region: RolodexText = None
    travel_restrictions: RolodexText = None


class KioskRolodexPhotoOut(BaseModel):
    """The worker's new photo, so the apps can update the worker page and
    the list row without a reload: a presigned, short-lived URL and the
    new `photo_version` (the apps' photo cache key)."""

    photo_url: str
    photo_version: str


# ── Labels ──


class LabelVocabOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kind: str
    key: str
    label: str
    description: str
    meta: dict
    sort_order: int
    is_active: bool
    # populated on every listing — counts label_templates referencing the key
    usage_count: int | None = None


class LabelVocabCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["type", "size", "dpi", "language"]
    key: str = Field(min_length=1, max_length=40, pattern=r"^[a-z0-9_-]+$")
    label: str = Field(min_length=1, max_length=80)
    description: str = ""
    meta: dict = Field(default_factory=dict)
    sort_order: int = 0
    # false keeps a row off the lists: a custom size made for one template
    # and not saved to the list (the builder's New template › Custom…)
    is_active: bool = True


class LabelVocabUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str | None = Field(None, min_length=1, max_length=80)
    description: str | None = None
    meta: dict | None = None
    sort_order: int | None = None
    is_active: bool | None = None


class LabelFieldOut(BaseModel):
    """One field the label builder offers (labels/fields.py FieldDef)."""
    key: str
    label: str
    kind: Literal["text", "number", "date"]
    mock: str


class LabelFieldGroupOut(BaseModel):
    key: str
    label: str
    label_types: list[str]
    fields: list[LabelFieldOut]


class LabelFieldsOut(BaseModel):
    """GET /labels/fields: the builder's field groups for one label type,
    plus every From-To header seen on a roster (each one is a dynamic
    `ft:<header>` field), in natural order."""
    groups: list[LabelFieldGroupOut]
    ft_headers: list[str]


class LabelPlaceholderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    key: str
    label: str
    description: str
    sample_value: str
    applies_to: list[str]
    sort_order: int
    is_active: bool
    usage_count: int | None = None


class LabelPlaceholderCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=40, pattern=r"^[a-z0-9_]+$")
    label: str = Field(min_length=1, max_length=80)
    description: str = ""
    sample_value: str = ""
    applies_to: list[str] = Field(default_factory=list)
    sort_order: int = 0


class LabelPlaceholderUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str | None = Field(None, min_length=1, max_length=80)
    description: str | None = None
    sample_value: str | None = None
    applies_to: list[str] | None = None
    sort_order: int | None = None
    is_active: bool | None = None


class LabelTemplateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str
    label_type: str
    size_key: str
    dpi_key: str
    language_key: str
    kind: str
    design: dict | None
    code: str | None
    version: int
    is_active: bool
    # V2 label_generation_code port — position-split + length-limit rules;
    # see api/routes/labels.py's _validate_generation_rules for the shape.
    generation_rules: dict = Field(default_factory=dict)
    # assignment set; [] = global. Populated by the route, not from_attributes.
    site_ids: list[uuid.UUID] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime
    # The label builder's tree (labels/templates_tree.py): a parent is
    # schema_version 2 (3 when its design has images) with no parent_id and
    # owns `dpis` and `samples`; a
    # child names its parent, the parent version it was generated from and
    # its hand edits on top (v<generated_from_version>.<child_edits>).
    parent_id: uuid.UUID | None = None
    schema_version: int = 1
    samples: dict[str, str] = Field(default_factory=dict)
    dpis: list[str] = Field(default_factory=list)
    generated_from_version: int | None = None
    child_edits: int = 0
    customized: bool = False
    is_old: bool = False


class LabelTemplateSaveOut(LabelTemplateOut):
    """PATCH / restore: the saved template, and the ids of the parent's
    customized children that this or an earlier parent save left out of
    date (the builder offers "Update from parent" for each)."""
    out_of_date: list[uuid.UUID] = Field(default_factory=list)


class LabelTemplateChildOut(LabelTemplateOut):
    """A DPI child in the tree. `out_of_date`: customized, and the parent
    has saved past the version it was generated from."""
    out_of_date: bool = False


class LabelTemplateTreeOut(LabelTemplateOut):
    """GET /labels/templates/tree: a top-level template — a builder parent
    with its children (current and Old), or an older single row with none.
    `family` is the name templates of one family share (a parent's name;
    an older row's name without its DPI marker)."""
    family: str
    children: list[LabelTemplateChildOut] = Field(default_factory=list)


class LabelTemplateVersionOut(BaseModel):
    """One saved state of a template; `label` is v7 or v7.2."""
    version: int
    child_edits: int
    label: str
    summary: str
    note: str
    created_by: uuid.UUID | None
    created_by_name: str | None
    created_at: datetime


class LabelTemplateVersionDetailOut(LabelTemplateVersionOut):
    design: dict | None
    code: str | None
    samples: dict[str, str]


class LabelTemplateVersionNoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str = Field(max_length=2000)


class LabelTemplateDeleteIn(BaseModel):
    """DELETE on a top-level template must carry its exact name."""
    model_config = ConfigDict(extra="forbid")

    typed_name: str | None = None


class LabelTemplateDeleteSummaryOut(BaseModel):
    children: list[str]
    generated_labels: int
    # the DPIs the delete leaves with no active Generic Rack and RU (Top)
    fallback_dpis_lost: list[str]


class LabelTemplateDeactivateSummaryOut(BaseModel):
    """What POST …/deactivate would turn off, and the DPIs it would leave
    with no active Generic Rack and RU (Top)."""
    rows: list[str]
    fallback_dpis_lost: list[str]


class LabelTemplateCloneIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)


class LabelTemplateDpiIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dpi: str


class LabelTemplateReplaceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    old_template_ids: list[uuid.UUID] = Field(min_length=1)


class LabelFontUsedByOut(BaseModel):
    template_id: uuid.UUID
    template_name: str


class LabelFontMetricsOut(BaseModel):
    """GET /labels/fonts/{id}/metrics, in font units: scale by font size /
    unitsPerEm. ascent/descent are positive distances from the baseline;
    advances covers printable ASCII (32-126)."""
    unitsPerEm: int
    ascent: int
    descent: int
    advances: dict[str, int]


class LabelFontOut(BaseModel):
    """A font-library file. `family`/`weight` place it in a label builder
    family (null for any other font); a `resident` font is Zebra's own
    (never pushed to a printer or served to a browser) and has
    `size_bytes` 0 until a copy is uploaded for its metrics; `source_url`
    is where `seed-label-fonts` downloaded it."""
    id: uuid.UUID
    name: str
    display_name: str
    size_bytes: int
    content_type: str
    uploaded_by: uuid.UUID | None
    uploaded_by_name: str | None
    created_at: datetime
    used_by: list[LabelFontUsedByOut]
    family: str | None = None
    weight: str | None = None
    resident: bool = False
    source_url: str | None = None


class LabelTemplateCreateIn(BaseModel):
    """A `design` with `"schema": 2` (or 3, with images) creates a builder
    parent (at 300 DPI) and its 203/300/600 children; `dpi_key` is then not
    needed. Any other body creates one row at `dpi_key`, as before."""
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    label_type: str
    size_key: str
    dpi_key: str | None = None
    language_key: str
    kind: Literal["design", "code"]
    design: dict | None = None
    code: str | None = None
    generation_rules: dict = Field(default_factory=dict)
    site_ids: list[uuid.UUID] | None = None
    samples: dict[str, str] | None = None
    is_active: bool = True


class LabelTemplateUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(None, min_length=1, max_length=120)
    description: str | None = None
    label_type: str | None = None
    size_key: str | None = None
    dpi_key: str | None = None
    language_key: str | None = None
    design: dict | None = None
    code: str | None = None
    is_active: bool | None = None
    generation_rules: dict | None = None
    site_ids: list[uuid.UUID] | None = None
    # builder parents only
    samples: dict[str, str] | None = None
    # the version's "what changed" line; generated from the diff when absent
    summary: str | None = Field(None, max_length=500)


class LabelCompileIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["design", "code"]
    design: dict | None = None
    code: str | None = Field(None, max_length=20000)
    size_key: str
    dpi_key: str
    language_key: str
    mode: Literal["placeholders", "sample"] = "placeholders"
    # a builder (schema 2 or 3) design's sample values, over the portal's
    # mock values; refused for anything else. `person:id` names the sample
    # person whose photo and logo a badge's images print (rank 80 only).
    samples: dict[str, str] | None = None
    # the template's label type: a builder preview mocks only that type's
    # fields (a key of another type previews blank, as it prints); an image
    # element needs `id_badge` (and language zpl)
    label_type: str | None = Field(None, max_length=64)
    # `print` resolves a builder design's images into their pictures (Test
    # print); `placeholder` (the preview, rendered by Labelary, which is
    # never sent a picture) prints each as a crossed box and reads none
    image_mode: Literal["print", "placeholder"] = "print"


class LabelCompileOut(BaseModel):
    code: str


class LabelZplPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # a badge photo is ~12k characters of Z64 at 300 DPI and ~47k at 600
    zpl: str = Field(min_length=1, max_length=250_000)
    size_key: str
    dpi_key: str
    # library fonts to embed (~DY) ahead of the label: the open fonts a
    # builder design prints with; never the resident one
    font_ids: list[uuid.UUID] = Field(default_factory=list, max_length=16)


class LabelTestRenderIn(BaseModel):
    """POST /labels/test-render: which template to fill with mock values,
    at the DPI of the printer it is for (the template's own: 422
    `dpi_mismatch` otherwise)."""
    model_config = ConfigDict(extra="forbid")

    template_id: uuid.UUID
    dpi_key: str = Field(min_length=1, max_length=40)


class LabelTestRenderOut(BaseModel):
    """One mock-data test label, rendered by the portal's render_label."""
    zpl: str
    template_name: str


class LabelPrinterEventIn(BaseModel):
    """POST /labels/printer-events: one piece of printer maintenance the
    portal performed over WebUSB, the twin of `KioskPrinterEventIn` without
    a kiosk. `event` is an enum with a single member today
    (`factory_reset`) so later maintenance becomes another member rather
    than another endpoint.

    `printer_model` / `printer_firmware` are whatever `~HI` reported and
    `printer_serial` is the WebUSB `serialNumber`; each is null when the
    printer or the browser never said. `failed_step` and `error` describe a
    run that did not finish, and are null for one that did. `error` is a
    message meant for a human, capped so a runaway device string cannot
    bloat the audit log."""
    model_config = ConfigDict(extra="forbid")

    event: Literal["factory_reset"]
    outcome: Literal["completed", "failed"]
    printer_model: str | None = Field(default=None, max_length=120)
    printer_firmware: str | None = Field(default=None, max_length=120)
    printer_serial: str | None = Field(default=None, max_length=120)
    calibrated: bool = False
    failed_step: str | None = Field(default=None, max_length=60)
    error: str | None = Field(default=None, max_length=500)


class LabelImageOut(BaseModel):
    """A static image in the label image library (ID badge templates): the
    original upload's upright pixel size, type and bytes."""
    id: uuid.UUID
    name: str
    width: int
    height: int
    mime: str
    size_bytes: int
    created_by: uuid.UUID | None
    created_by_name: str | None
    created_at: datetime


class LabelImageRasterIn(BaseModel):
    """POST /labels/images/raster: an image element's picture as the gray
    raster it prints from, at `dpi`: a library image (`static`, by
    `image_id`), or a person's photo or logo (`person_id`). The box is
    `w_in` x `h_in` before `rotation` (clockwise)."""
    model_config = ConfigDict(extra="forbid")

    source: Literal["photo", "logo", "static"]
    image_id: str | None = Field(None, max_length=64)
    person_id: str | None = Field(None, max_length=64)
    w_in: float = Field(gt=0, le=100)
    h_in: float = Field(gt=0, le=100)
    dpi: int = Field(ge=1, le=1200)
    fit: Literal["cover", "contain"]
    rotation: Literal[0, 90, 180, 270] = 0


class LabelSamplePeopleItemOut(BaseModel):
    """GET /labels/sample-people: one staff member or worker the builder can
    load as a badge's sample person. `company` is the one their badge names
    (Branding's for staff, a worker's partner), None when none; the photo
    and logo flags say whether their badge has one to print."""
    person_id: uuid.UUID
    name: str
    person_type: Literal["Staff", "Worker"]
    company: str | None
    has_photo: bool
    has_logo: bool


class LabelSamplePersonOut(BaseModel):
    """GET /labels/sample-person: one person's badge field values, {key:
    text} for every person key (labels/fields.py person_values), and
    whether their badge has a photo and a logo to print."""
    person_id: uuid.UUID
    values: dict[str, str]
    has_photo: bool
    has_logo: bool


# ── generate labels (runs, preview, generated) ──────────────────────

class LabelRunCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    initiative_id: uuid.UUID
    # No min_length here on purpose: an empty list must reach the route's
    # enqueue_run() call so it 422s as {"code": "invalid_label_types",
    # "problems": []} — the project's error shape — rather than a stock
    # pydantic validation error with no `code` at all.
    label_types: list[str]
    regenerate_existing: bool = False
    notify: bool = False
    # type key -> template id: the operator's per-type override of
    # select_template's auto-match. Also reaches enqueue_run() for
    # validation (unknown key, inactive template, wrong type) rather than
    # a stock pydantic error, so it 422s as {"code": "invalid_templates",
    # "problems": [...]}.
    templates: dict[str, uuid.UUID] = Field(default_factory=dict)
    # the printer DPI the run generates for: a `dpi` vocab key, checked by
    # enqueue_run (422 {"code": "invalid_dpi"})
    dpi_key: str = "300"


class LabelRunOut(BaseModel):
    id: uuid.UUID
    initiative_id: uuid.UUID
    initiative_name: str
    label_types: list[str]
    regenerate_existing: bool
    status: str
    cancel_requested: bool
    current_label_type: str | None
    current_item: str | None
    total: int
    processed: int
    generated: int
    skipped: int
    errors: int
    error_summary: dict
    error_details: list
    error: str | None
    requested_by: uuid.UUID
    requested_by_name: str
    notify: bool
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    worker_id: str | None
    # round(processed/total*100) or 0 when total is 0 (nothing queued yet).
    progress_pct: int
    # type key -> template id (text) — the operator's per-type override,
    # as validated and stored by enqueue_run.
    template_overrides: dict[str, str]
    dpi_key: str


class LabelGeneratePreviewInitiativeOut(BaseModel):
    id: uuid.UUID
    name: str
    client_name: str | None
    status: str
    scheduled_start: datetime | None
    source_name: str | None
    destination_name: str | None
    asset_count: int
    # The initiative's live (non-archived) containers — what a container
    # label type's run walks. The asset types label `asset_count` rows.
    container_count: int = 0


class LabelGeneratePreviewTemplateOut(BaseModel):
    id: uuid.UUID
    name: str
    version: int
    scope: Literal["site", "global"]


class LabelGeneratePreviewCandidateOut(BaseModel):
    id: uuid.UUID
    name: str
    version: int
    scope: Literal["site", "global", "other"]
    # populated only for scope 'other' — which other site(s) it's linked
    # to, since that's not otherwise visible from a bare candidate row.
    site_names: list[str]


class LabelGeneratePreviewTypeOut(BaseModel):
    key: str
    label: str
    # the auto-match (candidates[0] when its scope is site/global);
    # None both when there's no active template at all and when the
    # only active templates are 'other'-scoped (linked to a different
    # site) — an operator must pick one explicitly in that case too.
    template: LabelGeneratePreviewTemplateOut | None
    candidates: list[LabelGeneratePreviewCandidateOut]
    current: int
    stale: int


class LabelGeneratePreviewOut(BaseModel):
    initiative: LabelGeneratePreviewInitiativeOut
    types: list[LabelGeneratePreviewTypeOut]
    active_run_id: uuid.UUID | None


class GeneratedLabelOut(BaseModel):
    id: uuid.UUID
    entity_type: str
    entity_id: uuid.UUID
    # the human Asset ID (assets.legacy_id) — None for a non-asset entity.
    asset_id: int | None
    serial_number: str | None
    name: str | None
    label_type: str
    template_name: str
    template_version: int
    dpi_key: str
    generated_at: datetime
    stale: bool
    code: str


class GeneratedLabelBundleItemOut(BaseModel):
    id: uuid.UUID
    entity_type: Literal["asset", "container"]
    entity_id: uuid.UUID
    template_id: uuid.UUID
    template_name: str
    template_version: int
    language_key: str
    size_key: str
    dpi_key: str
    stale: bool
    generated_at: datetime
    code: str


class GeneratedLabelBundleOut(BaseModel):
    """Every generated label for one initiative + label type — the Print
    Labels page's print payload and its offline-cache entry. Not paged:
    an initiative's labels are bounded by its roster."""
    initiative_id: uuid.UUID
    label_type: str
    fetched_at: datetime
    labels: list[GeneratedLabelBundleItemOut]


# ── reports ───────────────────────────────────────────────────────

class ReportDefinitionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str
    report_type: str
    options: dict
    is_system: bool
    updated_at: datetime


class ReportDefinitionUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(None, min_length=1, max_length=120)
    description: str | None = Field(None, max_length=1000)
    options: dict | None = None


class ReportRunCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    definition_id: uuid.UUID
    # Optional — a Site & Move Survey may target a partner + manually
    # chosen sites with no initiative at all; every other report type
    # still requires one (routes/reports.py's create_run 422s otherwise).
    initiative_id: uuid.UUID | None = None
    options: dict = Field(default_factory=dict)
    notify: bool = False


class ReportRunNotifyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    notify: bool


class ReportRunOut(BaseModel):
    id: uuid.UUID
    definition_id: uuid.UUID
    definition_name: str
    report_type: str
    initiative_id: uuid.UUID | None
    initiative_name: str
    options: dict
    status: str
    error: str | None = None
    requested_by: uuid.UUID
    requested_by_name: str
    requested_rank: int
    notify: bool
    filename: str | None = None
    size_bytes: int | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime


class ReportDownloadOut(BaseModel):
    url: str


class SurveyPartnerOut(BaseModel):
    """One row of `GET /reports/site-move-survey/partners` — a logistics
    partner the Generate modal's Partner step can pick. The xlsx
    template itself lives on the report definition, not the partner, so
    this carries no template flag."""

    id: uuid.UUID
    name: str


class ScanHistoryPreviewStatusOut(BaseModel):
    """One status column of `GET /reports/move-scan-history/preview`, in
    `ScanHistoryData.statuses`'s "all" order — `in_pipeline` and
    `scan_count` let the modal derive both `status_columns` modes
    (pipeline / all) from this one response."""

    key: str
    label: str
    color: str
    in_pipeline: bool
    scan_count: int


class ScanHistoryPreviewInitiativeOut(BaseModel):
    id: uuid.UUID
    name: str
    client_name: str | None
    scheduled_start: datetime | None
    source_name: str | None
    destination_name: str | None


class ScanHistoryPreviewOut(BaseModel):
    initiative: ScanHistoryPreviewInitiativeOut
    total_assets: int
    scanned_assets: int
    completed: int
    completion_pct: int
    last_scan_at: datetime | None
    statuses: list[ScanHistoryPreviewStatusOut]


class TimesheetPreviewOut(BaseModel):
    """`GET /reports/timesheet/preview` — the Generate modal's KPI tiles,
    from the same gather the run uses. `too_many` replaces the numbers
    (all zero) when more entries match than the report can carry."""

    entries: int
    people: int
    days: int
    approved_minutes: int
    pending_minutes: int
    flagged_entries: int
    too_many: bool


# ── trucks ─────────────────────────────────────────────────────────

class TruckLastUpdate(BaseModel):
    recorded_at: datetime
    lat: float | None = None
    lng: float | None = None
    approximate_address: str = ""


class TruckItem(BaseModel):
    id: uuid.UUID
    legacy_id: int | None = None
    name: str
    driver_name: str | None = None
    co_driver_name: str | None = None
    team_drive: bool = False
    contact_info: str = ""
    status: str
    status_label: str
    status_color: str
    load_number: str | None = None
    seal_id: str | None = None
    tracking_type: dict = {}
    initiative_id: uuid.UUID | None = None
    initiative_name: str | None = None
    start_site_id: uuid.UUID | None = None
    start_site_name: str | None = None
    end_site_id: uuid.UUID | None = None
    end_site_name: str | None = None
    container_count: int = 0
    last_update: TruckLastUpdate | None = None
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class TruckContainerOut(BaseModel):
    id: uuid.UUID
    name: str
    status: str
    status_label: str
    status_color: str
    asset_count: int = 0


class TruckDetail(TruckItem):
    containers: list[TruckContainerOut] = []


class TruckCreateIn(BaseModel):
    name: str
    driver_name: str | None = None
    co_driver_name: str | None = None
    load_number: str | None = None
    seal_id: str | None = None
    team_drive: bool = False
    contact_info: str = ""
    status: str = "created"
    tracking_type: dict = {}
    initiative_id: uuid.UUID | None = None
    start_site_id: uuid.UUID | None = None
    end_site_id: uuid.UUID | None = None
    container_ids: list[uuid.UUID] = []
    model_config = ConfigDict(extra="forbid")


class TruckUpdateIn(BaseModel):
    """PATCH /trucks/{id} — every field optional; None (unset) means
    unchanged. container_ids, when present, REPLACES the crates on the
    truck; one that is on another truck comes off it."""

    name: str | None = None
    driver_name: str | None = None
    co_driver_name: str | None = None
    load_number: str | None = None
    seal_id: str | None = None
    team_drive: bool | None = None
    contact_info: str | None = None
    status: str | None = None
    tracking_type: dict | None = None
    initiative_id: uuid.UUID | None = None
    start_site_id: uuid.UUID | None = None
    end_site_id: uuid.UUID | None = None
    container_ids: list[uuid.UUID] | None = None
    model_config = ConfigDict(extra="forbid")


class TruckUpdateOut(BaseModel):
    id: uuid.UUID
    truck_id: uuid.UUID
    recorded_at: datetime
    location: str
    lat: float | None = None
    lng: float | None = None
    approximate_address: str = ""
    source: str = "manual"


class TruckUpdateCreateIn(BaseModel):
    location: str | dict
    approximate_address: str = ""
    recorded_at: datetime | None = None
    source: str = "manual"
    model_config = ConfigDict(extra="forbid")


class TruckTrailPoint(BaseModel):
    recorded_at: datetime
    lat: float
    lng: float


class TruckEndSite(BaseModel):
    name: str
    latitude: float
    longitude: float


class TruckMapPoint(BaseModel):
    id: uuid.UUID
    name: str
    status: str
    status_label: str
    status_color: str
    driver_name: str | None = None
    load_number: str | None = None
    seal_id: str | None = None
    last_update: TruckLastUpdate
    trail: list[TruckTrailPoint] = []
    end_site: TruckEndSite | None = None


class TruckSummary(BaseModel):
    in_transit: int
    active: int
    at_destination: int
    containers_on_board: int


class TruckEventOut(BaseModel):
    id: uuid.UUID
    truck_id: uuid.UUID
    recorded_at: datetime
    event: str
    event_kind: str | None = None
    stop: str | None = None
    source: str = "manual"


class TruckFeedEvent(BaseModel):
    """One shipment-feed event. `kind` picks which optional group is filled:
    location (location/lat/lng/address/source), trip (event/source),
    status (from_*/to_*), load/unload (container_*/asset_count/via, + from_truck/device for kiosk
    loads). `actor_name` is null for tracker location updates and when the
    audit row has no actor."""
    id: str
    at: datetime
    kind: Literal["location", "status", "load", "unload", "trip"]
    truck_id: uuid.UUID
    truck_name: str
    load_number: str | None = None
    initiative_id: uuid.UUID | None = None
    initiative_name: str | None = None
    actor_name: str | None = None
    # location
    location: str | None = None
    lat: float | None = None
    lng: float | None = None
    address: str | None = None
    source: str | None = None
    # trip
    event: str | None = None
    # status
    from_status: str | None = None
    from_label: str | None = None
    from_color: str | None = None
    to_status: str | None = None
    to_label: str | None = None
    to_color: str | None = None
    # load / unload
    via: Literal["kiosk", "portal", "import", "MacroPoint"] | None = None
    container_id: uuid.UUID | None = None
    container_name: str | None = None
    asset_count: int | None = None
    from_truck: str | None = None
    device: str | None = None


class TruckFeedPage(BaseModel):
    events: list[TruckFeedEvent]
    # Opaque cursor: pass it back verbatim as `before`; null = no older events.
    next_before: str | None = None


# ── MacroPoint manual update ─────────────────────────────────────────

class MacroPointRowOut(BaseModel):
    source: str
    kind: Literal["location", "trip_event"]
    recorded_at: datetime
    location: str | None = None
    address: str = ""
    event: str | None = None
    status_to: str | None = None
    status_to_label: str | None = None
    duplicate: bool = False


class MacroPointMatchOut(BaseModel):
    truck_id: uuid.UUID | None = None
    by: Literal["order", "tracker_id"] | None = None
    ambiguous_ids: list[uuid.UUID] = []


class MacroPointGroupOut(BaseModel):
    group_key: str
    id_number: str
    order_token: str | None = None
    carrier: str
    match: MacroPointMatchOut
    rows: list[MacroPointRowOut]
    new: int
    duplicates: int


class MacroPointErrorOut(BaseModel):
    source: str
    reason: str


class MacroPointTruckOption(BaseModel):
    id: uuid.UUID
    name: str
    status: str
    status_label: str
    tracker_id: str | None = None
    initiative_name: str | None = None


class MacroPointPreviewOut(BaseModel):
    groups: list[MacroPointGroupOut]
    errors: list[MacroPointErrorOut]
    trucks: list[MacroPointTruckOption]


class MacroPointResultRow(BaseModel):
    row: int
    source: str
    group_key: str | None = None
    id_number: str | None = None
    truck_id: uuid.UUID | None = None
    truck_name: str | None = None
    kind: Literal["location", "trip_event"] | None = None
    recorded_at: datetime | None = None
    detail: str = ""
    result: Literal["added", "duplicate", "skipped", "error"]
    status_change: str | None = None
    reason: str | None = None
    note: str | None = None


class MacroPointApplyOut(BaseModel):
    added: int
    duplicates: int
    skipped: int
    errors: int
    status_changes: int
    rows: list[MacroPointResultRow]


# ── warehouse ─────────────────────────────────────────────────────────

class AssetRef(BaseModel):
    id: uuid.UUID
    legacy_id: int | None = None
    serial_number: str | None = None
    name: str | None = None
    model_name: str | None = None
    status: str
    status_label: str
    status_color: str
    location_detail: str = ""
    # where the asset sits now (assets/placement.py): None unless the actor
    # may see its container / that container's truck
    container_id: uuid.UUID | None = None
    container_name: str | None = None
    truck_id: uuid.UUID | None = None
    truck_name: str | None = None


class StockLineOut(BaseModel):
    id: uuid.UUID
    site_id: uuid.UUID
    site_name: str
    container_id: uuid.UUID | None = None
    container_name: str | None = None
    model_id: uuid.UUID | None = None
    model_make: str | None = None
    model_model: str | None = None
    description: str
    quantity: int
    unit: str
    location_detail: str = ""
    notes: str = ""
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class StockLineCreateIn(BaseModel):
    site_id: uuid.UUID
    container_id: uuid.UUID | None = None
    model_id: uuid.UUID | None = None
    description: str
    quantity: int = Field(ge=0)
    unit: str = "each"
    location_detail: str = ""
    notes: str = ""
    model_config = ConfigDict(extra="forbid")


class StockLineUpdateIn(BaseModel):
    """PATCH — every field optional; None (unset) means unchanged EXCEPT
    container_id/model_id where an explicit null means 'clear'."""

    site_id: uuid.UUID | None = None
    container_id: uuid.UUID | None = None
    model_id: uuid.UUID | None = None
    description: str | None = None
    quantity: int | None = Field(default=None, ge=0)
    unit: str | None = None
    location_detail: str | None = None
    notes: str | None = None
    model_config = ConfigDict(extra="forbid")


class WarehouseSiteOut(BaseModel):
    id: uuid.UUID
    name: str
    code: str | None = None
    city: str | None = None
    region: str | None = None
    status: str
    status_label: str
    status_color: str
    container_count: int = 0
    asset_count: int = 0
    stock_line_count: int = 0
    stock_units: int = 0


class WarehouseContainerOut(BaseModel):
    id: uuid.UUID
    name: str
    rfid_tag: str | None = None
    container_type: str | None = None
    type_label: str | None = None
    type_color: str | None = None
    status: str
    status_label: str
    status_color: str
    location_detail: str = ""
    updated_at: datetime
    assets: list[AssetRef] = []
    stock: list[StockLineOut] = []


class WarehouseInventoryOut(BaseModel):
    site: WarehouseSiteOut
    containers: list[WarehouseContainerOut] = []
    loose_assets: list[AssetRef] = []
    loose_stock: list[StockLineOut] = []


class SpecLookupQueueIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_ids: list[uuid.UUID] | None = None


class SpecSuggestionOut(BaseModel):
    id: uuid.UUID
    model_id: uuid.UUID
    make: str
    model: str
    field: str
    value: str
    unit: str | None
    current_value: str | None
    source_url: str
    quote: str
    status: str
    created_at: datetime
    decided_at: datetime | None


class SpecSuggestionBulkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[uuid.UUID] = Field(min_length=1, max_length=1000)
    action: Literal["approve", "reject"]


class KioskSetupReaderOut(BaseModel):
    ip: str | None
    serial: str
    model: str | None


class KioskSetupReadOut(BaseModel):
    """What the portal holds for one kiosk's setup (GET /kiosk/setup)."""

    device_id: uuid.UUID
    initiative_id: uuid.UUID | None
    initiative_name: str | None
    site_id: uuid.UUID | None
    site_name: str | None
    scan_status: str | None
    scan_status_label: str | None
    station_type: StationType | None
    reader: KioskSetupReaderOut | None


# ── data cleanup (Dev → Database → Cleanup) ─────────────────────────


class CleanupCategoryPreview(BaseModel):
    key: str
    label: str
    description: str
    rows: int
    files: int


class CleanupGroupPreview(BaseModel):
    key: str
    label: str
    description: str
    needs_age: bool
    categories: list[CleanupCategoryPreview]


class CleanupPreviewOut(BaseModel):
    groups: list[CleanupGroupPreview]


class CleanupRunIn(BaseModel):
    group: str
    categories: list[str]
    # required for the groups that need an age; ignored for the others
    older_than_days: int | None = None


class CleanupCategoryResultOut(BaseModel):
    key: str
    rows_deleted: int
    files_deleted: int
    files_kept: int
    files_failed: int


class CleanupRunOut(BaseModel):
    group: str
    older_than_days: int | None
    categories: list[CleanupCategoryResultOut]


class DuplicateAssetOut(BaseModel):
    id: uuid.UUID
    name: str | None
    serial_number: str | None
    site_name: str | None
    status_label: str
    href: str


class DuplicateAssetGroupOut(BaseModel):
    serial: str
    items: list[DuplicateAssetOut]


class DuplicatePersonOut(BaseModel):
    id: uuid.UUID
    display_name: str
    email: str | None
    has_login: bool
    is_worker: bool
    href: str | None


class DuplicatePersonGroupOut(BaseModel):
    key: str            # unique per group; display names can read alike
    name: str
    items: list[DuplicatePersonOut]


class CleanupDuplicatesOut(BaseModel):
    assets: list[DuplicateAssetGroupOut]
    people: list[DuplicatePersonGroupOut]


class HealthSummaryOut(BaseModel):
    database_size_bytes: int
    version: str
    started_at: datetime
    latency_ms: float
    connections: int
    max_connections: int
    cache_hit_ratio: float | None


class HealthConnectionGroupOut(BaseModel):
    application_name: str
    state: str
    count: int
    oldest_query_seconds: float | None
    oldest_transaction_seconds: float | None
    waiting_on_lock: int


class HealthConnectionsOut(BaseModel):
    groups: list[HealthConnectionGroupOut]


class HealthTableOut(BaseModel):
    name: str
    rows: int
    total_bytes: int
    table_bytes: int
    index_bytes: int
    dead_rows: int
    dead_ratio: float | None
    last_vacuum_at: datetime | None
    last_analyze_at: datetime | None


class HealthTablesOut(BaseModel):
    tables: list[HealthTableOut]


class HealthVacuumOut(BaseModel):
    table: HealthTableOut
    duration_ms: int


class HealthStorageFolderOut(BaseModel):
    name: str
    objects: int
    bytes: int


class HealthStorageOut(BaseModel):
    folders: list[HealthStorageFolderOut]
    total_objects: int
    total_bytes: int
    measured_at: datetime


# ── App distribution (the separate Devices service) ──────────────────


class AppDistAuthorizeOut(BaseModel):
    """What the Devices service learns about a user's bearer token."""
    person_id: uuid.UUID
    display_name: str
    email: str | None
    client: Literal["portal", "kiosk"]
    kiosk_serial: str | None
    actions: list[Literal["view", "add", "change", "delete"]]
    password_change_required: bool
    read_only: bool
    read_only_message: str | None


class AppDistAuditIn(BaseModel):
    actor_person_id: uuid.UUID | None = None
    entity_type: Literal["appdist_app", "appdist_version", "appdist_device",
                         "appdist_apple"]
    entity_id: str
    action: Annotated[str, StringConstraints(max_length=64)]
    changes: dict = {}
    ip: str | None = None
