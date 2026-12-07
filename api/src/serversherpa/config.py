"""Application configuration.

All configuration is read from environment variables (prefix ``SS_``),
falling back to the repository-root ``.env`` file in development.
This module is the ONLY place configuration is read; the rest of the
codebase imports ``get_settings()``.
"""

import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# repo root = two levels up from api/src/serversherpa/config.py -> api/ -> root
_REPO_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SS_",
        env_file=_REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",  # .env also holds compose-only vars (POSTGRES_*, MINIO_*)
        frozen=True,
    )

    # ── Runtime ────────────────────────────────────────────
    env: Literal["development", "staging", "production"]
    log_level: str = "INFO"
    api_base_url: str
    # portal origin probed by the log-service for the 'web' registry row
    portal_origin: str = "http://localhost:5173"

    # ── Database ───────────────────────────────────────────
    database_url: SecretStr
    database_ssl: Literal["require", "disable"] = "require"
    # A managed database's own CA (base64 PEM, one .env line): when set,
    # every connection verifies the server against it (see db/tls.py).
    database_ca_b64: SecretStr | None = None
    database_pool_size: int = 10
    database_pool_max_overflow: int = 20

    # ── Auth / crypto ──────────────────────────────────────
    jwt_secret: SecretStr
    access_token_ttl_seconds: int = 900
    # Absolute session lifetime from login; refresh tokens rotate within the
    # window but every rotation inherits the original login's deadline.
    session_ttl_seconds: int = 86_400
    totp_encryption_key: SecretStr
    # "Remember this browser" at the 2FA step skips the code for this long.
    totp_trust_days: int = 7
    password_pepper: SecretStr
    # one bar for every password the API accepts (self-change, admin reset,
    # temp passwords); SS_PASSWORD_MIN_LENGTH overrides
    password_min_length: int = 8
    max_failed_logins: int = 10       # failures before temporary lockout
    lockout_seconds: int = 900        # lockout duration (15 min)
    # self-service password reset (POST /auth/password-reset/*)
    password_reset_ttl_minutes: int = 15          # reset link lifetime
    password_reset_rate_limit: int = 5            # /request calls per IP per hour
    password_reset_confirm_rate_limit: int = 20   # /check + /confirm calls per IP per hour
    # admin-sent account invites (POST /users with invite, POST /users/{id}/invite)
    invite_ttl_minutes: int = 1440                # invite link lifetime (24 hours)

    # ── Kiosk biometric sign-in (Android key attestation, iOS App Attest) ──
    # SHA-256 digests of the kiosk app's signing certificates that may enroll
    # a biometric key (release upload key, Play app signing key, and the debug
    # key in development): comma-separated hex, colons and case ignored.
    # Empty = every enroll is refused (attestation reason "package").
    kiosk_signing_digests: Annotated[list[str], NoDecode] = []
    # Google's attestation revocation list (security/attestation_status.py)
    attestation_status_url: str = "https://android.googleapis.com/attestation/status"
    # Accept Apple's development App Attest environment (dev only)
    kiosk_app_attest_development: bool = False
    # Refuse iOS biometric enrolls without an App Attest statement (turn on with SS-521)
    kiosk_ios_require_app_attest: bool = False

    # ── Optional apps (deploy/stack's STACK_APPS) ──────────
    # The optional apps this environment runs: comma-separated, lowercase
    # (wiki, kiosk, learn, status, mailpit). Unset or empty: every app counts
    # as on (dev, older stacks). "none": none of them is on. The portal hides
    # its links to an app that is off (GET /system/status → apps).
    apps: Annotated[list[str], NoDecode] = []

    # ── Scans ──────────────────────────────────────────────
    scans_history_default: int = Field(100, ge=1)  # history rows when caller omits limit
    # Scans the matching worker runs at once (scans of one asset or container
    # still run one at a time). The worker uses 1 to database_pool_size.
    scan_worker_lanes: int = 8

    # ── God mode ───────────────────────────────────────────
    # Comma-separated secret words that reveal the developer nav section.
    # MUST stay server-side: a VITE_* equivalent is inlined into the JS
    # bundle and greppable from devtools. Empty = feature disabled.
    god_mode_words: SecretStr = SecretStr("")
    god_mode_nav_color: str = "#00c853"

    # ── DB testing mode ────────────────────────────────────
    # Password gate above god mode + the devtools permission for the
    # Testing tab's snapshot/revert sessions. No default: until it is set
    # to a non-empty value, start/end refuse with 503
    # db_testing_password_not_configured (the tab is effectively disabled).
    db_testing_password: SecretStr | None = None

    # ── CORS / cookies ─────────────────────────────────────
    allowed_origins: str = ""
    cookie_domain: str = ""

    # ── Object storage ─────────────────────────────────────
    spaces_endpoint: str
    spaces_region: str
    spaces_bucket: str
    spaces_access_key: SecretStr
    spaces_secret_key: SecretStr
    spaces_presign_ttl_seconds: int = 600
    spaces_use_path_style: bool = False

    # ── Push ───────────────────────────────────────────────
    # Path to the FCM service-account key. Empty: push is not set up.
    fcm_service_account_file: str = ""
    # The same key as one base64 line (for hosts with no key file). The file
    # wins when both are set.
    fcm_service_account_b64: SecretStr = SecretStr("")

    # ── Email ──────────────────────────────────────────────
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_starttls: bool = True
    smtp_from: str = ""

    # ── Observability ──────────────────────────────────────
    sentry_dsn: str = ""

    # ── Labels ─────────────────────────────────────────────
    labelary_base_url: str = "https://api.labelary.com"

    # ── AI assistant ───────────────────────────────────────
    ai_enabled: bool = False
    ai_base_url: str = "http://localhost:11434/v1"
    ai_model: str = "qwen3:8b"
    ai_timeout_seconds: float = 60.0
    ai_reasoning_effort: str = ""  # "none" disables thinking on e.g. qwen3

    # ── Spec lookup (Claude API) ───────────────────────────
    # Makes / Models spec lookup via Claude web search. Empty key = not
    # configured: the worker idles and the portal says so.
    anthropic_api_key: SecretStr = SecretStr("")
    spec_lookup_model: str = "claude-sonnet-5"
    # Searches per model and thinking depth come from the "Lookup effort"
    # setting (System settings › AI lookup), not from the environment.

    # ── Reports ────────────────────────────────────────────
    # Node script that renders rack elevations (portal's RackElevation, SSR).
    # Empty = <repo>/portal/dist-node/render-rack.js.
    report_rack_renderer: str = ""
    # Node script that draws Container Labels PDFs (portal's jsPDF/bwip-js
    # port). Empty = <repo>/portal/dist-node/render-container-labels.js.
    report_container_label_renderer: str = ""
    report_node_bin: str = "node"

    # ── Wiki ───────────────────────────────────────────────
    # Origin the portal iframes/links the wiki SPA at (Vite dev server in
    # development; the built wiki app's own origin in production).
    wiki_origin: str = "http://localhost:5176"
    # Shared secret the wiki server presents to /wiki/internal/* routes —
    # those routes skip require_permission and trust this token instead.
    wiki_service_token: SecretStr = SecretStr("")
    wiki_max_upload_bytes: int = 1_073_741_824
    # Shared secret the separate Devices (app-distribution) service presents
    # to /app-distribution/internal/*, and the origin of its web app.
    devices_service_token: SecretStr = SecretStr("")
    devices_origin: str = "http://localhost:5180"
    # days a soft-deleted node stays restorable before the purge job drops it
    wiki_trash_days: int = 30
    # the wiki server's own origin, used by the worker for POST
    # /internal/render (export-to-PDF) with X-Wiki-Service-Token.
    wiki_render_url: str = "http://localhost:5177"
    # the most one export (worker) may hold: pages, and the summed size of
    # the files and page images it includes
    wiki_export_max_pages: int = 1000
    wiki_export_max_bytes: int = 2 * 1024 ** 3

    # ── Learning ───────────────────────────────────────────
    # Origin of the worker learn site (Vite dev server in development); the
    # invite emails' one-click links point here (learn_url below).
    learn_origin: str = "http://localhost:5179"

    # ── cert-worker (environments Sirdar builds on DigitalOcean) ─────
    # The account's renewal token: certificates and load balancers only.
    cert_do_token: SecretStr | None = None
    cert_lb_id: str = ""
    cert_names: str = ""                   # the public names, comma-separated
    cert_env: str = ""                     # certificates are named ss-<env>-<UTC time>
    cert_acme_directory: str = "https://acme-v02.api.letsencrypt.org/directory"
    cert_acme_key: SecretStr | None = None  # base64 of this environment's ACME account key
    cert_droplet_id: str = ""              # the droplet this worker runs on
    cert_challenge_port: int = 8089

    @field_validator("kiosk_signing_digests", mode="before")
    @classmethod
    def _split_signing_digests(cls, value):
        if isinstance(value, str):
            value = value.split(",")
        digests = []
        for item in value or []:
            digest = re.sub(r"[\s:]", "", str(item)).lower()
            if not digest:
                continue
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError(
                    f"SS_KIOSK_SIGNING_DIGESTS: {item!r} is not a hex SHA-256 digest")
            digests.append(digest)
        return digests

    @field_validator("apps", mode="before")
    @classmethod
    def _split_apps(cls, value):
        if isinstance(value, str):
            value = value.split(",")
        return [str(a).strip().lower() for a in value or [] if str(a).strip()]

    def app_on(self, app: str) -> bool:
        """Whether an optional app runs: every one when SS_APPS is unset or empty."""
        return not self.apps or app in self.apps

    @property
    def sync_database_url(self) -> str:
        """Database URL for synchronous drivers (Alembic uses psycopg)."""
        return self.database_url.get_secret_value().replace(
            "postgresql+asyncpg://", "postgresql+psycopg://"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()


def learning_on() -> bool:
    """Whether Learning runs in this environment. Read on every call (never
    cached at import), so a test that changes SS_APPS and clears
    get_settings's cache sees the change."""
    return get_settings().app_on("learn")


def learn_url(path: str) -> str:
    """An absolute learn-site URL (services/password_reset.portal_url's
    counterpart), e.g. learn_url("/start#t=<token>")."""
    return f"{get_settings().learn_origin.rstrip('/')}{path}"
