"""SQLAlchemy models. The schema of record is the Alembic migrations;
these models mirror them for application queries."""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Numeric,
    SmallInteger,
    String,
    Table,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import (
    ARRAY,
    BYTEA,
    CITEXT,
    INET,
    JSONB,
    TIMESTAMP,
    TSVECTOR,
    UUID,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    type_annotation_map = {
        uuid.UUID: UUID(as_uuid=True),
        datetime: TIMESTAMP(timezone=True),
        str: Text,
    }


class Person(Base):
    __tablename__ = "people"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    first_name: Mapped[str]
    last_name: Mapped[str]
    preferred_name: Mapped[str | None]
    email: Mapped[str | None] = mapped_column(CITEXT)
    phone: Mapped[str | None]
    job_title: Mapped[str | None]
    address_line1: Mapped[str | None]
    address_line2: Mapped[str | None]
    city: Mapped[str | None]
    region: Mapped[str | None]
    postal_code: Mapped[str | None]
    country: Mapped[str] = mapped_column(server_default="US")
    external_id: Mapped[str | None]
    badge_uid: Mapped[uuid.UUID] = mapped_column(
        server_default=text("gen_random_uuid()"))
    rfid_tag: Mapped[str | None]
    avatar_key: Mapped[str | None]
    notes: Mapped[str | None]
    source: Mapped[str] = mapped_column(server_default="manual")
    source_ref: Mapped[str | None]
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    archived_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    account: Mapped["UserAccount | None"] = relationship(
        back_populates="person", foreign_keys="UserAccount.person_id")
    role_grants: Mapped[list["PersonRole"]] = relationship(
        back_populates="person", foreign_keys="PersonRole.person_id")

    @property
    def display_name(self) -> str:
        return f"{self.preferred_name or self.first_name} {self.last_name}"


class UserAccount(Base):
    __tablename__ = "user_accounts"

    person_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("people.id"), primary_key=True)
    email: Mapped[str] = mapped_column(CITEXT)
    password_hash: Mapped[str | None]
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"))
    password_updated_at: Mapped[datetime | None]
    totp_secret_enc: Mapped[bytes | None] = mapped_column(BYTEA)
    totp_confirmed_at: Mapped[datetime | None]
    totp_required: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    totp_last_counter: Mapped[int | None] = mapped_column(BigInteger)
    failed_login_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    locked_until: Mapped[datetime | None]
    last_login_at: Mapped[datetime | None]
    last_login_ip: Mapped[str | None] = mapped_column(INET)
    disabled_at: Mapped[datetime | None]
    ui_prefs: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    person: Mapped[Person] = relationship(
        back_populates="account", foreign_keys=[person_id])


class PasswordHistory(Base):
    """Every password an account has had, newest first by created_at.
    Written only by services.password_policy.apply_password, which also
    trims it to HISTORY_KEEP rows. Read by the reuse rule."""
    __tablename__ = "password_history"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    person_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_accounts.person_id", ondelete="CASCADE"))
    password_hash: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=text("now()"))


class PasswordResetToken(Base):
    """A self-service reset link. Only the SHA-256 of the raw token is
    stored; the raw token lives only in the email. Single use: used_at is
    stamped on success, and on every older unused token when a newer link
    is requested (services/password_reset.py)."""
    __tablename__ = "password_reset_tokens"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    person_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_accounts.person_id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(unique=True)
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]
    requested_ip: Mapped[str | None]


class EmailOutbox(Base):
    """One outbound email, fully rendered at enqueue time (mail/outbox.py)
    and delivered by notification-worker (mail/delivery.py). status:
    queued → sending → sent | failed | skipped (no SMTP configured, or
    dropped by the send-time re-check; skip_reason says which)."""
    __tablename__ = "email_outbox"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    template: Mapped[str]
    to_address: Mapped[str] = mapped_column(CITEXT)
    person_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    subject: Mapped[str]
    html_body: Mapped[str]
    text_body: Mapped[str]
    # Set for notification mail: the registry kind and the inbox row it mirrors.
    kind: Mapped[str | None]
    notification_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("notifications.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(server_default="queued")
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    next_attempt_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    last_error: Mapped[str | None]
    # Reason code of a `skipped` row (migration 0110); NULL for every other status.
    skip_reason: Mapped[str | None]
    worker_id: Mapped[str | None]
    heartbeat_at: Mapped[datetime | None]
    # files to attach at delivery (migration 0109)
    attachments: Mapped[list | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    sent_at: Mapped[datetime | None]


class OrgColumns:
    """Shared shape for stakeholder organizations (clients, partners)."""

    phone: Mapped[str | None]
    website: Mapped[str | None]
    address_line1: Mapped[str | None]
    address_line2: Mapped[str | None]
    city: Mapped[str | None]
    region: Mapped[str | None]
    postal_code: Mapped[str | None]
    country: Mapped[str] = mapped_column(server_default="US")
    status: Mapped[str] = mapped_column(server_default="active")
    account_manager: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    logo_key: Mapped[str | None]


class Client(OrgColumns, Base):
    __tablename__ = "clients"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    name: Mapped[str] = mapped_column(CITEXT)
    code: Mapped[str | None] = mapped_column(CITEXT)
    tier: Mapped[str] = mapped_column(server_default="standard")
    notes: Mapped[str | None]
    source: Mapped[str] = mapped_column(server_default="manual")
    source_ref: Mapped[str | None]
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    archived_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class Partner(OrgColumns, Base):
    __tablename__ = "partners"
    __table_args__ = (
        CheckConstraint("parent_id IS NULL OR parent_id <> id",
                        name="ck_partners_parent_not_self"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    name: Mapped[str] = mapped_column(CITEXT)
    code: Mapped[str | None] = mapped_column(CITEXT)
    # keys under status_values record_type='partner_type'; API-validated
    # (composite FK can't cover arrays) — see initiatives.shipping_types
    partner_types: Mapped[list[str]] = mapped_column(
        ARRAY(Text), server_default=text("'{}'::text[]"))
    # freeform, unlike Client.tier — partners aren't tiered, they just
    # record which regions they service; NULL = unrecorded
    service_region: Mapped[str | None]
    notes: Mapped[str | None]
    # parent partner (subcontractor under a parent firm); display-only, no
    # access inheritance. Loops are refused by the API under an advisory lock.
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("partners.id", ondelete="SET NULL"), index=True)
    source: Mapped[str] = mapped_column(server_default="manual")
    source_ref: Mapped[str | None]
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    archived_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class Role(Base):
    __tablename__ = "roles"

    name: Mapped[str] = mapped_column(primary_key=True)
    description: Mapped[str]
    rank: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    scope_anchor: Mapped[str] = mapped_column(server_default="global")
    is_system: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    label: Mapped[str | None]
    color: Mapped[str | None]
    totp_required: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class PersonRole(Base):
    """One role a person holds or held. A client or partner role names its org,
    and no other role may: the CHECKs below (migrations 0128, 0009, 0002) are
    declared here so the developer deletes (devtools/cascade.py) can see them."""

    __tablename__ = "person_roles"
    __table_args__ = (
        CheckConstraint(
            "(role IN ('client_owner','client_admin','client_viewer','client_individual')) "
            "= (client_id IS NOT NULL)",
            name="person_roles_client_scope_check"),
        CheckConstraint(
            "(revoked_at IS NOT NULL) OR "
            "((role IN ('vendor_owner','vendor_admin','vendor_viewer')) "
            "= (partner_id IS NOT NULL))",
            name="person_roles_partner_scope_check"),
        CheckConstraint(
            "(revoked_at IS NULL) = (revoked_by IS NULL) OR granted_by IS NULL",
            name="person_roles_revoke_pair_check"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("people.id"))
    role: Mapped[str] = mapped_column(ForeignKey("roles.name"))
    client_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("clients.id"))
    partner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("partners.id"))
    granted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    granted_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    revoked_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    revoked_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    person: Mapped[Person] = relationship(
        back_populates="role_grants", foreign_keys=[person_id])


class ContactProfile(Base):
    """Per-org contact metadata (org_title + function tags), independent of
    person_roles so tier revoke+regrant never touches it. Exactly one of
    client_id/partner_id is set; unique-per-(person, org) is enforced by
    partial indexes in the migration, not by this table's declared PK."""

    __tablename__ = "contact_profiles"
    __table_args__ = (
        CheckConstraint("(client_id IS NOT NULL) != (partner_id IS NOT NULL)",
                        name="contact_profiles_org_scope_check"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("people.id"))
    client_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("clients.id"))
    partner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("partners.id"))
    org_title: Mapped[str | None]
    functions: Mapped[list] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb"))
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class ClientGroup(Base):
    """A named group of a client's assets, built from the From-To Owner column.
    Names are unique per client by their matching key (migration 0128)."""

    __tablename__ = "client_groups"
    __table_args__ = (UniqueConstraint("client_id", "name_key", name="client_groups_client_name_key"),)

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"))
    name: Mapped[str]
    name_key: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))


class ClientGroupAlias(Base):
    """An extra Owner spelling that resolves to a group."""

    __tablename__ = "client_group_aliases"
    __table_args__ = (UniqueConstraint("client_id", "alias_key", name="client_group_aliases_client_alias_key"),)

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    group_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("client_groups.id", ondelete="CASCADE"), index=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"))
    alias: Mapped[str]
    alias_key: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class ClientGroupDismissal(Base):
    """An Owner value an admin chose not to turn into a group."""

    __tablename__ = "client_group_dismissals"

    client_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("clients.id", ondelete="CASCADE"), primary_key=True)
    value_key: Mapped[str] = mapped_column(primary_key=True)
    dismissed_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    dismissed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))


class ClientContactGroup(Base):
    """Which groups a client_individual contact may see."""

    __tablename__ = "client_contact_groups"

    person_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("people.id", ondelete="CASCADE"), primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("clients.id", ondelete="CASCADE"), primary_key=True)
    # ON DELETE NO ACTION: a held group can't be deleted (see
    # clientgroups.service.delete_group)
    group_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("client_groups.id"), primary_key=True)


# View created by migration 0128: each asset's newest roster row per client.
# It lives on its own MetaData so nothing ever tries to create it as a table
# (Base.metadata is what devtools and the cascade helper walk).
_views = MetaData()
asset_owner_current = Table(
    "asset_owner_current", _views,
    Column("asset_id", UUID(as_uuid=True)),
    Column("client_id", UUID(as_uuid=True)),
    Column("owner", Text),
    Column("owner_group_id", UUID(as_uuid=True)),
)


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    __table_args__ = (
        # a rotated row must point at its successor
        CheckConstraint("(rotated_at IS NULL) = (replaced_by IS NULL)",
                        name="auth_sessions_rotation_pair_check"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    person_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_accounts.person_id"))
    family_id: Mapped[uuid.UUID]
    token_hash: Mapped[str]
    expires_at: Mapped[datetime]
    rotated_at: Mapped[datetime | None]
    replaced_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("auth_sessions.id"))
    revoked_at: Mapped[datetime | None]
    revoke_reason: Mapped[str | None]
    ip_address: Mapped[str | None] = mapped_column(INET)
    user_agent: Mapped[str | None]
    # which app minted the login: "portal" | "kiosk". A kiosk login skips
    # the 2FA challenge, so its session is held to the kiosk routes.
    client: Mapped[str] = mapped_column(server_default="portal")
    # The move a move-password kiosk session is locked to. NULL on every other
    # session, where it means "not locked": never empty it on a move session
    # (services/auth.lost_its_move refuses one that lost its move).
    initiative_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("initiatives.id"))
    # The kiosk serial a kiosk session belongs to: bound by its first
    # /kiosk/heartbeat (first binding wins), carried through rotation. Config
    # sync over the person heartbeat serves only this serial.
    kiosk_serial: Mapped[str | None]
    # How the session signed in: "password" | "link" | "move" | "biometric"
    # (migration 0107; NULL on older rows). Set only by start_session from
    # the route that signed in, carried through rotation; never taken from
    # anything the client reports.
    login_method: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class TotpBackupCode(Base):
    """One-time recovery codes; only the Argon2 hash is stored."""

    __tablename__ = "totp_backup_codes"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    person_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_accounts.person_id", ondelete="CASCADE"))
    code_hash: Mapped[str]
    used_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class TrustedDevice(Base):
    """A browser that checked "Remember this browser" at 2FA time. The
    cookie token is stored as SHA-256 (pure randomness, like refresh
    tokens)."""

    __tablename__ = "trusted_devices"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    person_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_accounts.person_id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(unique=True)
    user_agent: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    last_used_at: Mapped[datetime | None]
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]


class KioskPairRequest(Base):
    """One 'link with phone' attempt from a kiosk. The kiosk keeps the
    poll token (only its sha256 is stored); a portal user approves the
    code on their phone; the kiosk's next poll claims a fresh session
    and the row becomes `claimed` (one-shot). Expiry is derived from
    expires_at, never stored as a status. Rows older than a day are
    deleted opportunistically on the next create."""

    __tablename__ = "kiosk_pair_requests"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    code: Mapped[str] = mapped_column(unique=True)
    poll_token_hash: Mapped[str]
    serial: Mapped[str] = mapped_column(CITEXT)
    kiosk_name: Mapped[str]
    status: Mapped[str] = mapped_column(server_default=text("'pending'"))
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    ip_address: Mapped[str | None]
    expires_at: Mapped[datetime]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class Attachment(Base):
    __tablename__ = "attachments"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    entity_type: Mapped[str]
    entity_id: Mapped[uuid.UUID]
    kind: Mapped[str]
    storage_key: Mapped[str]
    filename: Mapped[str]
    content_type: Mapped[str]
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    deleted_at: Mapped[datetime | None]
    # who may read it: everyone / internal / admin (access/visibility.py)
    visibility: Mapped[str] = mapped_column(server_default="everyone")
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class WorkerLevel(Base):
    __tablename__ = "worker_levels"

    level: Mapped[str] = mapped_column(primary_key=True)
    rank: Mapped[int] = mapped_column(Integer)
    title: Mapped[str]
    description: Mapped[str] = mapped_column(server_default="")
    expected_skills: Mapped[list] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb"))
    color: Mapped[str]
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class WorkerProfile(Base):
    __tablename__ = "worker_profiles"

    person_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("people.id"), primary_key=True)
    partner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("partners.id"))
    trade: Mapped[str | None]
    level: Mapped[str | None] = mapped_column(ForeignKey("worker_levels.level"))
    status: Mapped[str] = mapped_column(server_default="active")
    status_note: Mapped[str | None]
    will_travel: Mapped[bool | None]        # None = not set (migration 0118)
    travel_region: Mapped[str | None]
    travel_restrictions: Mapped[str | None]
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class WorkerCertification(Base):
    __tablename__ = "worker_certifications"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("people.id"))
    name: Mapped[str]
    issuer: Mapped[str | None]
    issued_on: Mapped[date | None] = mapped_column(Date)
    expires_on: Mapped[date | None] = mapped_column(Date)
    # 'learning' rows are written by a learning sign-off (migration 0109)
    source: Mapped[str] = mapped_column(server_default="manual")
    learning_initiative_id: Mapped[uuid.UUID | None]
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class RolePermission(Base):
    __tablename__ = "role_permissions"

    role: Mapped[str] = mapped_column(
        ForeignKey("roles.name", ondelete="CASCADE"), primary_key=True)
    resource: Mapped[str] = mapped_column(primary_key=True)
    action: Mapped[str] = mapped_column(primary_key=True)


class AccessGroup(Base):
    __tablename__ = "access_groups"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    name: Mapped[str]
    description: Mapped[str] = mapped_column(server_default="")
    icon: Mapped[str] = mapped_column(server_default="users")
    totp_required: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class AccessGroupMember(Base):
    __tablename__ = "access_group_members"

    group_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("access_groups.id", ondelete="CASCADE"), primary_key=True)
    person_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("people.id"), primary_key=True)
    added_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    added_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class NotificationGroup(Base):
    """A named list of people: a name, a description, Active or Paused (`enabled`),
    its members and their join/leave requests. A group decides nothing about
    delivery (migration 0112 dropped its channels, quiet hours, days and the rest):
    a person's own switches and schedule do (notifications/email.py). What it hears
    about is its watches (NotificationWatch); migration 0113 dropped its hidden
    event categories."""

    __tablename__ = "notification_groups"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    name: Mapped[str] = mapped_column(CITEXT)
    description: Mapped[str] = mapped_column(server_default="")
    enabled: Mapped[bool] = mapped_column(server_default=text("true"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class NotificationGroupMember(Base):
    __tablename__ = "notification_group_members"

    group_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("notification_groups.id", ondelete="CASCADE"), primary_key=True)
    person_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("people.id", ondelete="CASCADE"), primary_key=True)
    added_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    added_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class NotificationMembershipRequest(Base):
    """A person's self-service request to join or leave a notification
    group; decided by anyone with notifications:change. One pending
    request per (group, person) — enforced by a partial unique index in
    the migration, not by this table's declared PK."""

    __tablename__ = "notification_membership_requests"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    group_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("notification_groups.id", ondelete="CASCADE"))
    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("people.id"))
    action: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="pending")
    note: Mapped[str] = mapped_column(server_default="")
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    decided_at: Mapped[datetime | None]
    decision_note: Mapped[str] = mapped_column(server_default="")
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class ResourceGroupGate(Base):
    __tablename__ = "resource_group_gates"

    resource: Mapped[str] = mapped_column(primary_key=True)
    group_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("access_groups.id", ondelete="CASCADE"), primary_key=True)


class PermissionOverride(Base):
    __tablename__ = "permission_overrides"

    person_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("people.id"), primary_key=True)
    resource: Mapped[str] = mapped_column(primary_key=True)
    action: Mapped[str] = mapped_column(primary_key=True)
    allow: Mapped[bool] = mapped_column(Boolean)
    set_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    set_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    actor_person_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    entity_type: Mapped[str]
    entity_id: Mapped[str | None]
    action: Mapped[str]
    changes: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    ip: Mapped[str | None] = mapped_column(INET)
    at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class SiteType(Base):
    __tablename__ = "site_types"

    key: Mapped[str] = mapped_column(primary_key=True)
    label: Mapped[str]
    description: Mapped[str] = mapped_column(server_default="")
    sort_order: Mapped[int] = mapped_column(Integer)
    icon: Mapped[str | None]
    color: Mapped[str]
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class StatusValue(Base):
    """One row per (entity, status) pair. record_type is validated in code
    against status/registry.py, not by a DB constraint — the registry is the
    source of truth for which types exist."""

    __tablename__ = "status_values"

    record_type: Mapped[str] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(primary_key=True)
    label: Mapped[str]
    description: Mapped[str] = mapped_column(server_default="")
    color: Mapped[str]
    sort_order: Mapped[int] = mapped_column(Integer, server_default="0")
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    # 0-100 or null (excluded from the weighted-progress calc); generic
    # column, seeded for the asset vocabulary's workflow statuses
    progress_weight: Mapped[int | None] = mapped_column(Integer)
    # Asset statuses only: {"portal","kiosk_web","kiosk_app"} -> yes/no/dev.
    # NULL reads as all "yes" (active) or all "no" (inactive); see
    # status/availability.py.
    availability: Mapped[dict | None] = mapped_column(JSONB)


class Site(Base):
    __tablename__ = "sites"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    name: Mapped[str] = mapped_column(CITEXT)
    code: Mapped[str | None] = mapped_column(CITEXT)
    site_type: Mapped[str | None] = mapped_column(ForeignKey("site_types.key"))
    status: Mapped[str] = mapped_column(server_default="active")
    address_line1: Mapped[str | None]
    address_line2: Mapped[str | None]
    city: Mapped[str | None]
    region: Mapped[str | None]
    postal_code: Mapped[str | None]
    country: Mapped[str] = mapped_column(server_default="US")
    latitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    timezone: Mapped[str | None]
    dc_provider: Mapped[str | None]
    partner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("partners.id"))
    notes: Mapped[str | None]
    source: Mapped[str] = mapped_column(server_default="manual")
    source_ref: Mapped[str | None]
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    archived_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class SiteClient(Base):
    __tablename__ = "site_clients"

    site_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("sites.id", ondelete="CASCADE"), primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("clients.id"), primary_key=True)
    linked_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    linked_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class RawSurveyEntry(Base):
    """Append-only submission trail — the scans-raw of surveys. ANY
    field_key is accepted (strays allowed, V2 raw-editor parity); no FK
    to the registry."""

    __tablename__ = "raw_survey_data"

    id: Mapped[int] = mapped_column(BigInteger, Identity(),
                                    primary_key=True)
    site_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("sites.id"))
    field_key: Mapped[str]
    value: Mapped[dict | list | str | int | bool | None] = mapped_column(JSONB)
    captured_at: Mapped[datetime]
    submitted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    device_id: Mapped[str] = mapped_column(server_default="")
    source: Mapped[str] = mapped_column(server_default="")
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class SiteSurveyEntry(Base):
    """Current answer per (site, field); UNIQUE enforced; raw_id =
    provenance (the raw_survey_data row this answer came from)."""

    __tablename__ = "site_survey_data"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    site_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("sites.id"))
    field_key: Mapped[str]
    value: Mapped[dict | list | str | int | bool] = mapped_column(JSONB)
    raw_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("raw_survey_data.id"))
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class AssetCategory(Base):
    __tablename__ = "asset_categories"

    key: Mapped[str] = mapped_column(primary_key=True)
    label: Mapped[str]
    description: Mapped[str] = mapped_column(server_default="")
    sort_order: Mapped[int] = mapped_column(Integer)
    color: Mapped[str]
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class AssetModel(Base):
    """Catalog row (legacy assets_make_model). Dual-unit columns are always
    written in pairs — assets/units.py computes the missing partner."""

    __tablename__ = "asset_models"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    make: Mapped[str] = mapped_column(CITEXT)
    model: Mapped[str] = mapped_column(CITEXT)
    category: Mapped[str | None] = mapped_column(ForeignKey("asset_categories.key"))
    ru_size: Mapped[int | None] = mapped_column(Integer)
    weight_lbs: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    weight_kg: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    length_in: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    width_in: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    height_in: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    length_cm: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    width_cm: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    height_cm: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    mount_type: Mapped[str | None]
    rail_type: Mapped[str | None]
    form_factor: Mapped[str | None]      # standalone | chassis | node | null (0068)
    knowledge: Mapped[str] = mapped_column(server_default="")
    review_dismissed_at: Mapped[datetime | None]
    private: Mapped[bool] = mapped_column(server_default=text("false"))           # 0080: never sent to Claude
    spec_lookup_skip: Mapped[bool] = mapped_column(server_default=text("false"))  # 0080: junk, don't look up
    specs_looked_up_at: Mapped[datetime | None]                                   # 0080
    legacy_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class AssetModelAlias(Base):
    __tablename__ = "asset_model_aliases"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    model_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("asset_models.id", ondelete="CASCADE"))
    alias: Mapped[str] = mapped_column(CITEXT, unique=True)
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class SpecLookupJob(Base):
    """spec-lookup-worker's queue (0080). Same claim shape as
    LabelGenerationRun, plus priority (0 sweep, 10 "Find missing specs",
    20 per-model button) and next_attempt_at for retry backoff. One
    queued/running job per model (partial unique index)."""
    __tablename__ = "spec_lookup_jobs"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    model_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("asset_models.id", ondelete="CASCADE"))
    priority: Mapped[int] = mapped_column(Integer, server_default="0")
    status: Mapped[str] = mapped_column(server_default="queued")
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    next_attempt_at: Mapped[datetime | None]
    requested_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    error: Mapped[str | None]
    input_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    search_count: Mapped[int] = mapped_column(Integer, server_default="0")
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    heartbeat_at: Mapped[datetime | None]
    worker_id: Mapped[str | None]


class SpecSuggestion(Base):
    """One value Claude found for one model field (0080). `value` is the
    normalized text ("2", "38.5", "rails"); `previous_value` is the field's
    value, in the same unit, when the suggestion was made — approve/undo
    refuse with field_changed when the model no longer matches."""
    __tablename__ = "spec_suggestions"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    model_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("asset_models.id", ondelete="CASCADE"))
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("spec_lookup_jobs.id", ondelete="SET NULL"))
    field: Mapped[str]
    value: Mapped[str]
    unit: Mapped[str | None]
    source_url: Mapped[str]
    quote: Mapped[str]
    previous_value: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="pending")
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    decided_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class Asset(Base):
    __tablename__ = "assets"
    __mapper_args__ = {"eager_defaults": True}

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    serial_number: Mapped[str | None] = mapped_column(CITEXT)
    name: Mapped[str | None] = mapped_column(CITEXT)
    rfid_tag: Mapped[str | None] = mapped_column(CITEXT)
    pod_number: Mapped[str | None]
    model_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("asset_models.id"))
    client_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("clients.id"))
    site_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("sites.id"))
    location_detail: Mapped[str] = mapped_column(server_default="")
    status: Mapped[str] = mapped_column(server_default="unknown")
    status_record_type: Mapped[str] = mapped_column(
        server_default=text("'asset'"))  # GENERATED column; never written
    # Migration 0138: when the status, and the site and location together,
    # became true; NULL = unknown. An older scan never overwrites them
    # (status_rules/recency.py), so whoever writes one writes its time.
    status_at: Mapped[datetime | None]
    location_at: Mapped[datetime | None]
    has_rails: Mapped[bool | None] = mapped_column(Boolean)
    last_seen_at: Mapped[datetime | None]
    legacy_id: Mapped[int] = mapped_column(  # the human Asset ID (0047)
        BigInteger, unique=True,
        server_default=text("nextval('asset_number_seq')"))
    source: Mapped[str] = mapped_column(server_default="manual")
    source_ref: Mapped[str | None]
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    archived_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class Container(Base):
    __tablename__ = "containers"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    name: Mapped[str] = mapped_column(CITEXT)
    rfid_tag: Mapped[str | None] = mapped_column(CITEXT)
    container_type: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="available")
    status_record_type: Mapped[str] = mapped_column(
        server_default=text("'container'"))  # GENERATED column; never written
    status_at: Mapped[datetime | None]  # when the status became true (0138), as on assets
    type_record_type: Mapped[str] = mapped_column(
        server_default=text("'container_type'"))  # GENERATED; never written
    site_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("sites.id"))
    # Migration 0057 — Container Labels: V2's `containers.move_id`, ported
    # as an initiative link (V3 had no such link before).
    initiative_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("initiatives.id", ondelete="SET NULL"))
    # Migration 0058 — the Container Labels tag now lives on the
    # container itself (CHECK constraint enforces the five keys in
    # serversherpa.labels.tags.LABEL_TAG_KEYS).
    label_tag: Mapped[str | None] = mapped_column()
    location_detail: Mapped[str] = mapped_column(server_default="")
    last_audit_at: Mapped[datetime | None]
    audit_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    last_validated_at: Mapped[datetime | None]
    legacy_id: Mapped[int | None] = mapped_column(BigInteger)
    source: Mapped[str] = mapped_column(server_default="manual")
    source_ref: Mapped[str | None]
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    archived_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class Truck(Base):
    """A truckload on a move (V2 parity). Status keys live in status_values
    record_type='truck'; containers ride via truck_containers, each on one
    truck at most."""

    __tablename__ = "trucks"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    legacy_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    name: Mapped[str] = mapped_column(CITEXT)
    driver_name: Mapped[str | None]
    co_driver_name: Mapped[str | None]
    team_drive: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    contact_info: Mapped[str] = mapped_column(server_default="")
    status: Mapped[str] = mapped_column(server_default="created")
    status_record_type: Mapped[str] = mapped_column(
        server_default=text("'truck'"))  # GENERATED column; never written
    load_number: Mapped[str | None]
    seal_id: Mapped[str | None] = mapped_column(String(24))
    tracking_type: Mapped[dict] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb"))
    initiative_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("initiatives.id", ondelete="SET NULL"))
    start_site_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("sites.id", ondelete="SET NULL"))
    end_site_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("sites.id", ondelete="SET NULL"))
    # When the current trip began: set whenever status changes into
    # active/in_transit from any other status (trucks/trip.py).
    trip_started_at: Mapped[datetime | None]
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    archived_at: Mapped[datetime | None]


class TruckContainer(Base):
    """A crate on a truck. A crate is on one truck at most, archived and finished
    trucks included; trucks/crates.py is the only writer."""

    __tablename__ = "truck_containers"
    __table_args__ = (
        Index("uq_truck_containers_container_id", "container_id", unique=True),
    )

    truck_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("trucks.id", ondelete="CASCADE"), primary_key=True)
    container_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("containers.id", ondelete="CASCADE"), primary_key=True)
    added_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class TruckUpdate(Base):
    """One location report. `location` is V2's raw "lat, lng" text; lat/lng
    are the parsed numbers the map uses (NULL when unparsable). `source_ref`
    is the dedup key of an imported report (MacroPoint), unique per truck;
    NULL for hand-entered rows."""

    __tablename__ = "truck_updates"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    truck_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("trucks.id", ondelete="CASCADE"))
    recorded_at: Mapped[datetime]
    location: Mapped[str]
    lat: Mapped[float | None]
    lng: Mapped[float | None]
    approximate_address: Mapped[str] = mapped_column(server_default="")
    source: Mapped[str] = mapped_column(server_default="manual")
    source_ref: Mapped[str | None]


class TruckEvent(Base):
    """A tracked trip event with no coordinates — e.g. MacroPoint "Departed
    at Pickup". `event` is the raw text; `event_kind` (arrived/departed) and
    `stop` (pickup/drop_off/a named stop) are parsed from it when it has the
    "<Arrived|Departed> at <stop>" shape. `source_ref` dedups like
    TruckUpdate.source_ref."""

    __tablename__ = "truck_events"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    truck_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("trucks.id", ondelete="CASCADE"))
    recorded_at: Mapped[datetime]
    event: Mapped[str]
    event_kind: Mapped[str | None]
    stop: Mapped[str | None]
    source: Mapped[str] = mapped_column(server_default="manual")
    source_ref: Mapped[str | None]
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class StockLine(Base):
    """Counted stock at a warehouse site — "24 × PDU, 30A" — optionally
    inside a container and/or linked to a catalog model. No status: its
    state is quantity (0 allowed) and archived_at."""

    __tablename__ = "stock_lines"
    __table_args__ = (
        CheckConstraint("quantity >= 0", name="ck_stock_lines_quantity_nonneg"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    site_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("sites.id"))
    container_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("containers.id", ondelete="SET NULL"))
    model_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("asset_models.id", ondelete="SET NULL"))
    description: Mapped[str] = mapped_column(Text)
    quantity: Mapped[int] = mapped_column(Integer)
    unit: Mapped[str] = mapped_column(Text, server_default="each")
    location_detail: Mapped[str] = mapped_column(Text, server_default="")
    notes: Mapped[str] = mapped_column(Text, server_default="")
    source: Mapped[str] = mapped_column(Text, server_default="manual")
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    archived_at: Mapped[datetime | None] = mapped_column()


class ContainerAsset(Base):
    __tablename__ = "container_assets"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    container_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("containers.id", ondelete="CASCADE"))
    asset_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("assets.id"), unique=True)
    added_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    added_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    last_validated_at: Mapped[datetime | None]


class DockPass(Base):
    """A finished pass a Dock Station laptop sent (migration 0120), kept so a
    retried send gets the same reply. `id` is the laptop's own pass id, not
    generated here."""

    __tablename__ = "dock_passes"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    device_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("devices.id", ondelete="CASCADE"))
    container_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("containers.id", ondelete="SET NULL"))
    closed_at: Mapped[datetime]
    reply: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class RawScan(Base):
    """One unprocessed scan from a kiosk/reader — the inbox. The future
    matcher moves rows to processed_scans (true move: copy + delete);
    unmatched rows just stay here. Append-only, log_entries-style."""

    __tablename__ = "raw_scans"

    id: Mapped[int] = mapped_column(BigInteger, Identity(),
                                    primary_key=True)
    scanned_value: Mapped[str] = mapped_column(CITEXT)
    scan_type: Mapped[str]
    scan_type_record_type: Mapped[str] = mapped_column(
        server_default=text("'scan'"))  # GENERATED column; never written
    status: Mapped[str | None]
    status_record_type: Mapped[str] = mapped_column(
        server_default=text("'asset'"))  # GENERATED column; never written
    scanned_at: Mapped[datetime]
    device_id: Mapped[str] = mapped_column(server_default="")
    operator_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id"))
    site_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("sites.id"))
    location_detail: Mapped[str] = mapped_column(server_default="")
    source: Mapped[str] = mapped_column(server_default="")
    match_attempted_at: Mapped[datetime | None] = mapped_column(
        comment="last matcher attempt; NULL = never tried")
    # kiosk ingest (migration 0063)
    client_scan_id: Mapped[uuid.UUID | None] = mapped_column(
        comment="kiosk-generated scan id; UNIQUE where set, so a retried "
                "batch adds no second raw row (once the row has been "
                "processed, the worker drops the resend by the same id on "
                "processed_scans)")
    scan_status: Mapped[str | None] = mapped_column(
        comment="checkpoint the scanning device was set to, as reported — "
                "un-FK'd device data (cf. devices.scan_status); `status` is "
                "the vocabulary-checked column the matcher copies")
    initiative_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("initiatives.id", ondelete="SET NULL"),
        comment="the move this scan belongs to (the kiosk's current move)")
    # RFID sightings of an asset from another of the client's moves
    # (migration 0098): recorded, and the scan worker runs only the status
    # rules that ask for sightings (an "Off-move sighting equals true"
    # condition).
    off_move: Mapped[bool] = mapped_column(server_default=text("false"))
    # scan troubleshooting (migration 0125): the kiosk's own match, as
    # reported (device data, no FK), and the matcher's latest attempt
    # (scans/matching.py MatchTrace)
    kiosk_asset_id: Mapped[uuid.UUID | None]
    match_trace: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class ProcessedScan(Base):
    """A matched scan — the permanent record. Carries a copy of the raw
    context; person_id is the MATCHED person (badge scan), operator_id
    is who ran the scanner. CHECK enforces the match_type target FK."""

    __tablename__ = "processed_scans"
    __table_args__ = (
        # Mirrors migration 0025. Declared here so schema walkers (the
        # devtools force-delete flow) can see that the match FKs, though
        # nullable, cannot be nulled while match_type points at them.
        CheckConstraint(
            "(match_type = 'asset' AND asset_id IS NOT NULL) OR "
            "(match_type = 'container' AND container_id IS NOT NULL) OR "
            "(match_type = 'person' AND person_id IS NOT NULL)",
            name="processed_scans_match_target_chk"),
        # migration 0137: a kiosk scan is processed once, however often the
        # kiosk sends it
        Index("uq_processed_scans_client_scan_id", "client_scan_id",
              unique=True,
              postgresql_where=text("client_scan_id IS NOT NULL")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    scanned_value: Mapped[str] = mapped_column(CITEXT)
    scan_type: Mapped[str]
    scan_type_record_type: Mapped[str] = mapped_column(
        server_default=text("'scan'"))  # GENERATED column; never written
    status: Mapped[str | None]
    status_record_type: Mapped[str] = mapped_column(
        server_default=text("'asset'"))  # GENERATED column; never written
    scanned_at: Mapped[datetime]
    device_id: Mapped[str] = mapped_column(server_default="")
    operator_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id"))
    site_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("sites.id"))
    location_detail: Mapped[str] = mapped_column(server_default="")
    source: Mapped[str] = mapped_column(server_default="")
    raw_scan_id: Mapped[int | None] = mapped_column(BigInteger)
    match_type: Mapped[str]
    match_record_type: Mapped[str] = mapped_column(
        server_default=text("'processed_scan'"))  # GENERATED; never written
    asset_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("assets.id"))
    container_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("containers.id"))
    person_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id"))
    processed_at: Mapped[datetime]
    archived_at: Mapped[datetime | None]
    off_move: Mapped[bool] = mapped_column(server_default=text("false"))  # migration 0098
    # migration 0125: copied from the raw row (manual status edits get a
    # "manual" trace), so the processed record keeps the whole context
    kiosk_asset_id: Mapped[uuid.UUID | None]
    match_trace: Mapped[dict | None] = mapped_column(JSONB)
    client_scan_id: Mapped[uuid.UUID | None]
    scan_status: Mapped[str | None]
    initiative_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("initiatives.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class StatusRule(Base):
    """Admin-authored scan automation: when a scan with trigger_status
    matches a trigger_match_type entity, conditions (AND-only) gate the
    typed actions. Evaluated by the scan-matching worker."""

    __tablename__ = "status_rules"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    name: Mapped[str]
    description: Mapped[str] = mapped_column(server_default="")
    trigger_status: Mapped[str]
    trigger_status_record_type: Mapped[str] = mapped_column(
        server_default=text("'asset'"))  # GENERATED column; never written
    trigger_match_type: Mapped[str]
    trigger_match_record_type: Mapped[str] = mapped_column(
        server_default=text("'processed_scan'"))  # GENERATED; never written
    priority: Mapped[int] = mapped_column(server_default="10")
    enabled: Mapped[bool] = mapped_column(server_default=text("true"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    conditions: Mapped[list["StatusRuleCondition"]] = relationship(
        cascade="all, delete-orphan",
        order_by="StatusRuleCondition.position")
    actions: Mapped[list["StatusRuleAction"]] = relationship(
        cascade="all, delete-orphan", order_by="StatusRuleAction.position")


class StatusRuleCondition(Base):
    __tablename__ = "status_rule_conditions"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    rule_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("status_rules.id", ondelete="CASCADE"))
    position: Mapped[int]
    field: Mapped[str]
    operator: Mapped[str]
    value: Mapped[str | None]


class StatusRuleAction(Base):
    __tablename__ = "status_rule_actions"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    rule_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("status_rules.id", ondelete="CASCADE"))
    position: Mapped[int]
    action_type: Mapped[str]
    params: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))


class StatusRuleExecution(Base):
    """One row per rule fire (or per failed scan — then processed_scan_id
    is NULL and error is set; the scan txn rolled back)."""

    __tablename__ = "status_rule_executions"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    rule_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("status_rules.id", ondelete="SET NULL"))
    rule_name: Mapped[str]
    processed_scan_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("processed_scans.id"))
    conditions_met: Mapped[bool]
    actions_applied: Mapped[list] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb"))
    error: Mapped[str | None]
    executed_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    duration_ms: Mapped[int] = mapped_column(server_default="0")
    # the reprocess job that produced this row (migration 0136); NULL for live scans
    reprocess_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("scan_reprocess_jobs.id", ondelete="SET NULL"), index=True)


class ScanReprocessJob(Base):
    """One developer-run replay of a move's last 24 hours of device scans through the status
    rules (migration 0136). mode: dry_run reports only, apply writes. status: queued ->
    running -> done | failed. Deleting the move deletes its jobs; a deleted job leaves its
    status_rule_executions rows with reprocess_job_id NULL."""

    __tablename__ = "scan_reprocess_jobs"
    __table_args__ = (
        CheckConstraint("mode IN ('dry_run','apply')", name="ck_scan_reprocess_jobs_mode"),
        CheckConstraint("status IN ('queued','running','done','failed')",
                        name="ck_scan_reprocess_jobs_status"),
        Index("ix_scan_reprocess_jobs_initiative", "initiative_id", text("created_at DESC")),
        Index("ix_scan_reprocess_jobs_active", "status",
              postgresql_where=text("status IN ('queued','running')")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))
    initiative_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("initiatives.id", ondelete="CASCADE"))
    mode: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="queued")
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    scans_total: Mapped[int] = mapped_column(server_default="0")
    scans_done: Mapped[int] = mapped_column(server_default="0")
    results: Mapped[dict | list | None] = mapped_column(JSONB)
    error: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class StatusRuleNotified(Base):
    """When a status rule's Notify action last told anyone about a matched thing (an asset,
    container or person), migration 0115. The action (status_rules/notify.py) notifies about
    the same thing again only an hour later, and checks and sets this row in one upsert. The
    thing is not a foreign key; deleting the rule deletes its rows."""

    __tablename__ = "status_rule_notified"

    rule_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("status_rules.id", ondelete="CASCADE"), primary_key=True)
    subject_type: Mapped[str] = mapped_column(primary_key=True)
    subject_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    notified_at: Mapped[datetime]


class Device(Base):
    """One row per piece of scanning hardware; device_type discriminates
    (initiatives-style unification). wan_ip/lan_ip/uptime_seconds are
    the router block — NULL for other families. serial is the future
    registration endpoint's upsert key. Hard-delete only; deletes are
    audited. A fixed reader's name = its reported raw_scans.device_id
    (the tags-read derivation key) — renaming a reader zeroes its
    tags-read count until new scans report under the new name. A fixed
    reader's lan_ip doubles as its network address."""

    __tablename__ = "devices"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    device_type: Mapped[str]
    type_record_type: Mapped[str] = mapped_column(
        server_default=text("'device_type'"))  # GENERATED; never written
    name: Mapped[str] = mapped_column(CITEXT)
    model: Mapped[str | None]
    version: Mapped[str | None]
    serial: Mapped[str | None] = mapped_column(CITEXT)
    mac: Mapped[str | None] = mapped_column(CITEXT)
    site_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("sites.id"))
    wan_ip: Mapped[str | None]
    lan_ip: Mapped[str | None]
    antennas_connected: Mapped[int | None] = mapped_column(SmallInteger)
    connection_type: Mapped[str | None]
    scan_status: Mapped[str | None]
    scan_status_record_type: Mapped[str] = mapped_column(
        server_default=text("'asset'"))  # GENERATED; never written
    sub_type: Mapped[str | None]   # kiosk: laptop/pi/web/android/zebra/ios
    current_initiative_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("initiatives.id"))
    vpn_status: Mapped[str | None]
    uptime_seconds: Mapped[int | None] = mapped_column(BigInteger)
    last_seen_at: Mapped[datetime | None]
    token_expires_at: Mapped[datetime | None]
    raw_info: Mapped[dict] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb"))
    registered_at: Mapped[datetime] = mapped_column(
        server_default=text("now()"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    # who is signed in on this kiosk right now (set by the sign-in
    # heartbeat, cleared by /kiosk/sign-out)
    session_person_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    session_login_method: Mapped[str | None]
    session_started_at: Mapped[datetime | None]
    # kiosk station type ('label' | 'rfid' | 'timeclock' | 'dock'; 0105, 0120) and the
    # paired RFID reader; set by POST /kiosk/setup, never by the heartbeat (migration 0088)
    station_type: Mapped[str | None]
    rfid_reader_ip: Mapped[str | None] = mapped_column(INET)
    rfid_reader_serial: Mapped[str | None]
    rfid_reader_model: Mapped[str | None]
    rfid_reader_versions: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    rfid_paired_at: Mapped[datetime | None]
    # Clear Setup: a pending request for this kiosk to drop its Kiosk Setup.
    # Repeated on every heartbeat reply until the kiosk acknowledges this
    # exact id (migration 0086). All NULL = nothing pending.
    setup_clear_id: Mapped[uuid.UUID | None]
    setup_clear_requested_at: Mapped[datetime | None]
    setup_clear_requested_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    # GL.iNet router agent (migration 0087). approval_state NULL = not an
    # agent router. Reports are stored only while 'approved' AND the
    # report's secret matches agent_secret_hash; pending_secret_hash is a
    # newer secret seen since (reinstall/reset/impersonation) that an
    # approval promotes. Hashes are sha256 hex of the router's 256-bit secret.
    approval_state: Mapped[str | None]
    approved_at: Mapped[datetime | None]
    approved_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    agent_secret_hash: Mapped[str | None]
    pending_secret_hash: Mapped[str | None]
    secret_mismatch: Mapped[bool] = mapped_column(server_default=text("false"))
    agent_source_ip: Mapped[str | None]
    # RFID station key (migration 0098): only the sha256 of the per-device
    # upload secret is stored; the raw key is shown once at issue.
    station_key_hash: Mapped[str | None] = mapped_column()
    station_key_initiative_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("initiatives.id", ondelete="SET NULL"))   # the ONE move the key covers
    station_key_issued_at: Mapped[datetime | None]
    station_key_issued_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    station_key_issued_via: Mapped[str | None]   # password | link | biometric | move_password
    # Kiosk settings in the portal (migration 0099): one whole config
    # document, newest whole config wins (services/kiosk_config.py).
    # config NULL = the kiosk has never reported and the portal never edited.
    config: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    config_version: Mapped[int] = mapped_column(server_default=text("0"))
    config_changed_at: Mapped[datetime | None]
    config_source: Mapped[str | None]            # kiosk | portal
    config_changed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    config_reported_at: Mapped[datetime | None]  # last report of any kind
    config_applied_version: Mapped[int | None]   # what the kiosk says it runs
    # Personal device (migration 0107): the one person this phone belongs
    # to, who may enroll a biometric key on it. Set by an admin in the portal.
    personal_person_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    personal_set_at: Mapped[datetime | None]
    personal_set_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    # Device offline notice (migration 0114): when the notification worker's device check
    # announced that this covered device stopped checking in (services/device_online.py says
    # which are covered and when one is offline). Set with the announcement, so one outage
    # is announced once, and cleared once the device is seen again. NULL = no notice out.
    offline_notified_at: Mapped[datetime | None]


class BiometricKey(Base):
    """A device-bound EC P-256 key a person signs kiosk sign-in challenges
    with (migration 0107). One live key per (person, device): a partial
    unique index where revoked_at is null. password_sign_in_at is the
    30-day anchor; last_nonce is the last challenge's jti (single use)."""

    __tablename__ = "biometric_keys"
    __table_args__ = (
        Index("biometric_keys_live_person_device_key", "person_id", "device_id",
              unique=True, postgresql_where=text("revoked_at IS NULL")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    person_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("people.id", ondelete="CASCADE"))
    device_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("devices.id", ondelete="CASCADE"))
    public_key: Mapped[bytes] = mapped_column(LargeBinary)  # DER SubjectPublicKeyInfo
    key_alg: Mapped[str] = mapped_column(server_default=text("'ES256'"))
    # "tee" | "strongbox" | "secure_enclave" | "unattested" (iOS without App Attest, SS-521)
    security_level: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    password_sign_in_at: Mapped[datetime]
    last_used_at: Mapped[datetime | None]
    last_nonce: Mapped[str | None]
    revoked_at: Mapped[datetime | None]
    revoke_reason: Mapped[str | None]


class KioskSound(Base):
    """An uploaded kiosk sound kept in the Spaces bucket (migration 0099).
    Configs name it by id (`{"kind": "upload", "id": <id>}`)."""

    __tablename__ = "kiosk_sounds"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    name: Mapped[str]
    content_type: Mapped[str]
    size: Mapped[int]
    storage_key: Mapped[str] = mapped_column(unique=True)
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    uploaded_from_device: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("devices.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class DeviceDhcpLease(Base):
    """One DHCP lease/reservation on a device, synced by the (future)
    heartbeat via UNIQUE (device_id, mac). reserved and up are
    orthogonal — a static reservation can be online."""

    __tablename__ = "device_dhcp_leases"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    device_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("devices.id", ondelete="CASCADE"))
    mac: Mapped[str] = mapped_column(CITEXT)
    ip: Mapped[str | None]
    hostname: Mapped[str | None]
    reserved: Mapped[bool] = mapped_column(server_default=text("false"))
    up: Mapped[bool] = mapped_column(server_default=text("false"))
    last_seen_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class Initiative(Base):
    """Unified V2 projects/events/moves. initiative_type discriminates;
    the move-only block stays NULL for the other types and is retained
    (not wiped) on an admin type change."""

    __tablename__ = "initiatives"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    name: Mapped[str] = mapped_column(CITEXT)
    # A short code labels print (migration 0100): unique when set
    # (ux_initiatives_code, case-insensitive), NULL for most rows.
    code: Mapped[str | None] = mapped_column(CITEXT)
    description: Mapped[str | None]
    # '#rrggbb' lowercase; the calendar and timeline bars paint with it.
    # NULL is legal and falls back to the status color at render time.
    color: Mapped[str | None]
    initiative_type: Mapped[str]
    type_record_type: Mapped[str] = mapped_column(
        server_default=text("'initiative_type'"))  # GENERATED; never written
    sub_type: Mapped[str | None]
    sub_type_record_type: Mapped[str] = mapped_column(
        server_default=text("'initiative_sub_type'"))  # GENERATED; never written
    status: Mapped[str] = mapped_column(server_default="planned")
    status_record_type: Mapped[str] = mapped_column(
        server_default=text("'initiative'"))  # GENERATED; never written
    client_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("clients.id"))
    # Move password for kiosk sign-in: encrypted (admins reveal it), keyed
    # fingerprint (unique; the lookup), and the move's hidden kiosk identity.
    kiosk_password_enc: Mapped[str | None]
    kiosk_password_fp: Mapped[str | None]
    kiosk_person_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    site_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("sites.id"))
    location: Mapped[str | None]
    scheduled_start: Mapped[datetime | None]
    scheduled_end: Mapped[datetime | None]
    sky_command_project_id: Mapped[str | None]
    origin_site_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("sites.id"))
    destination_site_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("sites.id"))
    real_start_at: Mapped[datetime | None]
    real_end_at: Mapped[datetime | None]
    priority_devices: Mapped[bool | None]
    shipping_types: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    shipping_partner_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("partners.id"))
    origin_tech_partner_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("partners.id"))
    origin_cable_partner_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("partners.id"))
    origin_logistics_partner_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("partners.id"))
    destination_tech_partner_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("partners.id"))
    destination_cable_partner_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("partners.id"))
    destination_logistics_partner_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("partners.id"))
    origin_vendor_involved: Mapped[bool | None]
    destination_vendor_involved: Mapped[bool | None]
    # The move's remembered From-To column matches (0142), stripped columns by
    # name only; NULL until a matched file is imported.
    ft_matches: Mapped[dict | None] = mapped_column(JSONB)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    archived_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class InitiativePerson(Base):
    __tablename__ = "initiative_people"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    initiative_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("initiatives.id", ondelete="CASCADE"))
    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("people.id"))
    work_type: Mapped[str | None]
    work_type_record_type: Mapped[str] = mapped_column(
        server_default=text("'initiative_work_type'"))  # GENERATED; never written
    site_worked_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("sites.id"))
    rating: Mapped[int | None] = mapped_column(SmallInteger)
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class InitiativeLink(Base):
    """parent contains child. Any type may parent any type; the API
    enforces acyclicity (the DB only blocks direct self-links)."""

    __tablename__ = "initiative_links"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    parent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("initiatives.id", ondelete="CASCADE"))
    child_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("initiatives.id", ondelete="CASCADE"))
    role: Mapped[str | None]
    sort_order: Mapped[int | None]
    notes: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class InitiativeAsset(Base):
    """Per-move asset roster (V2 moves_assets_list). Assets reach a move
    only via the future bulk-import script or dev seeding — no
    interactive picker."""

    __tablename__ = "initiative_assets"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    initiative_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("initiatives.id", ondelete="CASCADE"))
    asset_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("assets.id"))
    priority_wave: Mapped[str | None] = mapped_column(String(30))
    disposition: Mapped[str | None]
    owner: Mapped[str | None]
    # The client group this row's Owner resolved to (migration 0128); SET NULL
    # when the group is deleted so the raw owner text still stands.
    owner_group_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("client_groups.id", ondelete="SET NULL"), index=True)
    source_pod: Mapped[str | None]
    destination_pod: Mapped[str | None]
    source_rack: Mapped[str | None]
    source_ru: Mapped[Decimal | None] = mapped_column(Numeric)
    source_verified: Mapped[bool | None] = mapped_column(Boolean)
    source_position: Mapped[str | None]
    destination_rack: Mapped[str | None]
    destination_ru: Mapped[Decimal | None] = mapped_column(Numeric)
    destination_verified: Mapped[bool | None] = mapped_column(Boolean)
    destination_position: Mapped[str | None]
    cable_info: Mapped[str | None]
    vendor_involved: Mapped[bool | None] = mapped_column(Boolean)
    raw_ft: Mapped[dict | None] = mapped_column(JSONB)
    label_info: Mapped[dict | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(server_default="loaded_in_system")
    status_record_type: Mapped[str] = mapped_column(
        server_default=text("'asset'"))  # GENERATED column; never written
    status_at: Mapped[datetime | None]  # when the status became true (0138), as on assets
    # The latest updated From-To that changed this row (0142); NULL until one
    # does. `updated_at` can't say this: scans and manual edits set it too.
    ft_updated_at: Mapped[datetime | None]
    # Whether that update changed the destination; calculated by the importer.
    ft_location_changed: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"))
    # What it changed: {job_id, status (the row's at the time), fields}.
    ft_changes: Mapped[dict | None] = mapped_column(JSONB)
    added_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class TimeEntry(Base):
    """One clock-in/clock-out span for the punch-clock + timesheet-approval
    suite. status walks open -> pending -> approved/rejected. A partial
    unique index (migration 0028) enforces at most one open entry per
    person at a time."""

    __tablename__ = "time_entries"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("people.id"))
    initiative_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("initiatives.id"))
    site_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("sites.id"))
    clock_in_at: Mapped[datetime]
    clock_out_at: Mapped[datetime | None]
    break_minutes: Mapped[int] = mapped_column(server_default="0")
    status: Mapped[str] = mapped_column(server_default="open")
    status_record_type: Mapped[str] = mapped_column(
        server_default=text("'time_entry'"))  # GENERATED column; never written
    source: Mapped[str] = mapped_column(server_default="punch")
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("devices.id", ondelete="SET NULL"))   # the kiosk, when source='kiosk'
    notes: Mapped[str] = mapped_column(server_default="")
    adjusted: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    adjust_reason: Mapped[str | None]
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    approved_at: Mapped[datetime | None]
    reject_reason: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class ImportJob(Base):
    """Queued background import work. The API only creates rows and serves
    status; the separate import-worker process claims queued rows
    (FOR UPDATE SKIP LOCKED) and does all parsing and writing — an import
    can never affect API readiness or response times."""

    __tablename__ = "import_jobs"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    kind: Mapped[str]              # 'move_assets' | 'asset_bulk_update' | 'move_setup'
    initiative_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("initiatives.id", ondelete="CASCADE"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    # who queued the job to write its data (the commit routes set it with phase "commit"). NULL
    # when nobody has: never committed, a move setup (its creator queues it), or queued before
    # migration 0119. The finished / failed notice then goes to created_by alone.
    committed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    filename: Mapped[str]
    file_key: Mapped[str] = mapped_column(server_default="")
    options: Mapped[dict] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb"))
    # none_as_null: a bare JSONB type stores Python None as a JSON 'null'
    # literal (still non-NULL), which would defeat "payload IS NULL" checks
    # used to detect that a terminal job's payload has been cleared.
    payload: Mapped[list | None] = mapped_column(JSONB(none_as_null=True))
    phase: Mapped[str] = mapped_column(server_default="validate")
    status: Mapped[str] = mapped_column(server_default="queued")
    total_rows: Mapped[int] = mapped_column(Integer, server_default="0")
    processed_rows: Mapped[int] = mapped_column(Integer, server_default="0")
    created_count: Mapped[int] = mapped_column(Integer, server_default="0")
    updated_count: Mapped[int] = mapped_column(Integer, server_default="0")
    error_count: Mapped[int] = mapped_column(Integer, server_default="0")
    results: Mapped[dict | None] = mapped_column(JSONB)
    cancel_requested: Mapped[bool] = mapped_column(server_default=text("false"))
    error: Mapped[str | None]
    progress_at: Mapped[datetime | None]
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class SystemProcess(Base):
    """Heartbeat registry — one row per process name, upserted at
    startup (a restart overwrites; no run history). Status is derived
    at read time in system/registry.py, never stored here."""

    __tablename__ = "processes"

    name: Mapped[str] = mapped_column(primary_key=True)
    kind: Mapped[str]                    # 'service' | 'worker' | 'probe'
    pid: Mapped[int | None] = mapped_column(Integer)
    hostname: Mapped[str] = mapped_column(server_default="")
    started_at: Mapped[datetime | None]
    heartbeat_at: Mapped[datetime | None]
    stopped_at: Mapped[datetime | None]
    meta: Mapped[dict] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb"))


class LogEntry(Base):
    """One log record from any process; id is the ordering + streaming
    cursor. Size is bounded by the log-service's retention pass."""

    __tablename__ = "log_entries"

    id: Mapped[int] = mapped_column(BigInteger, Identity(),
                                    primary_key=True)
    process: Mapped[str]
    level: Mapped[str]
    levelno: Mapped[int] = mapped_column(Integer)
    logger: Mapped[str] = mapped_column(server_default="")
    message: Mapped[str]
    extra: Mapped[dict] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb"))
    at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class SystemConfig(Base):
    """Section-keyed JSONB config. 'logging' is seeded by 0024;
    'logging_cursor' is written only by the log-service."""

    __tablename__ = "system_config"

    section: Mapped[str] = mapped_column(primary_key=True)
    data: Mapped[dict] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb"))
    updated_at: Mapped[datetime] = mapped_column(
        server_default=text("now()"))
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id"))


class Note(Base):
    """Global polymorphic notes (attachments-style entity_type/entity_id).
    Soft-deleted like attachments. Each note carries a visibility level
    (everyone / internal / admin, see access/visibility.py)."""

    __tablename__ = "notes"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    entity_type: Mapped[str]
    entity_id: Mapped[uuid.UUID]
    body: Mapped[str]
    # who may read it: everyone / internal / admin (access/visibility.py)
    visibility: Mapped[str] = mapped_column(server_default="everyone")
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    deleted_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class PendingDelete(Base):
    """God-mode staging area for a hard delete. entity_label is a
    display-only snapshot taken at mark time — it never updates, so the
    list stays readable even if the target changes before reconcile runs."""

    __tablename__ = "pending_deletes"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    entity_type: Mapped[str]
    entity_id: Mapped[uuid.UUID]
    entity_label: Mapped[str] = mapped_column(server_default="")
    marked_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    marked_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class DbBackup(Base):
    """Metadata row for one full-database dump (Dev -> Database ->
    Backups). The dump bytes live in Spaces at storage_key — when
    `encrypted`, sealed with the creator's own account password
    (services.db_backup), which is never stored here, never in this
    row, never in the audit log."""

    __tablename__ = "db_backups"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    filename: Mapped[str]
    storage_key: Mapped[str]
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    encrypted: Mapped[bool] = mapped_column(server_default=text("true"))
    # 'manual' (Dev -> Database -> Backups) or 'testing_snapshot' (taken by
    # the db-testing-worker at the start of a testing session) — the
    # Backups tab labels the latter with a chip.
    purpose: Mapped[str] = mapped_column(server_default=text("'manual'"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class DbTestingSession(Base):
    """One password-gated 'DB testing mode' session (Dev -> Database ->
    Testing): snapshot the database, let the user make changes, then
    either revert to the snapshot or keep the changes. Processed by the
    db-testing-worker, never inline in the API request — a pg_dump/psql
    restore is too slow (and a revert too disruptive) to run in a request.

    Only one session may be in an unfinished state at a time — enforced by
    a partial unique index (migration 0059) on status IN ('snapshotting',
    'active', 'reverting')."""

    __tablename__ = "db_testing_sessions"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    # snapshotting -> active -> reverting -> ended (ended_with: reverted|kept)
    # any state can instead land on 'failed' (see `error`)
    status: Mapped[str]
    snapshot_backup_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("db_backups.id", ondelete="SET NULL"))
    # table -> row count, captured right after the snapshot dump; the
    # status endpoint diffs this against live counts to report `changes`
    row_counts: Mapped[dict] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb"))
    # start time; `changes.audit_rows` counts audit_log rows after this
    audit_watermark: Mapped[datetime]
    started_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    started_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    ended_at: Mapped[datetime | None]
    ended_with: Mapped[str | None]           # 'reverted' | 'kept' | null
    error: Mapped[str | None]
    worker_id: Mapped[str | None]
    heartbeat_at: Mapped[datetime | None]
    # the admin broadcast-banner config as it was before testing turned its
    # own banner on — restored verbatim when the session ends (revert or
    # keep) so the maintenance banner never gets stuck on "testing mode"
    previous_banner: Mapped[dict | None] = mapped_column(JSONB)


class LabelVocab(Base):
    """Label dropdown vocabularies; `kind` discriminates type/size/dpi/
    language. Kind-specific facts live in meta (sizes: width_in/height_in/
    has_tab; dpis: dots; languages: family). Codegen keys off well-known
    `key` values — rows only control what the UI offers."""
    __tablename__ = "label_vocab"

    kind: Mapped[str] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(primary_key=True)
    label: Mapped[str]
    description: Mapped[str] = mapped_column(server_default="")
    meta: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    sort_order: Mapped[int] = mapped_column(Integer, server_default="0")
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class LabelPlaceholder(Base):
    """Catalog of {token} fields the builder offers; sample_value drives
    editor previews; applies_to filters by label-type key."""
    __tablename__ = "label_placeholders"

    key: Mapped[str] = mapped_column(primary_key=True)
    label: Mapped[str]
    description: Mapped[str] = mapped_column(server_default="")
    sample_value: Mapped[str] = mapped_column(server_default="")
    applies_to: Mapped[list[str]] = mapped_column(
        ARRAY(Text), server_default=text("'{}'::text[]"))
    sort_order: Mapped[int] = mapped_column(Integer, server_default="0")
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class LabelTemplate(Base):
    """kind='design' rows own element-model JSON (inches; compiled to
    printer code on demand); kind='code' rows own raw pasted code with
    {placeholder} tokens. Exactly one payload per row (CHECK, 0042).
    The creator is captured by the audit log.

    The label builder's templates form a tree (0102, labels/templates_tree.py):
    a parent (`schema_version` 2, or 3 when its design has images; no
    `parent_id`) holds the design and its
    `samples`, and owns one child per DPI in `dpis`, each a full copy of
    the design pinned to its `dpi_key`. A child counts its hand edits in
    `child_edits` on top of the parent version it was generated from;
    `customized` children are never regenerated, and an `is_old` child is a
    customized one kept inactive after an update from the parent. Rows
    from before the builder are schema 1 with no parent."""
    __tablename__ = "label_templates"
    __table_args__ = (
        CheckConstraint("parent_id IS NULL OR schema_version >= 2",
                        name="ck_label_templates_child_schema"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    name: Mapped[str] = mapped_column(CITEXT, unique=True)
    description: Mapped[str] = mapped_column(server_default="")
    label_type: Mapped[str]
    size_key: Mapped[str]
    dpi_key: Mapped[str]
    language_key: Mapped[str]
    kind: Mapped[str]
    # none_as_null: a bare JSONB type stores Python None as a JSON 'null'
    # literal (still non-NULL), which would defeat the payload CHECK's
    # "exactly one of design/code is populated" contract.
    design: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    code: Mapped[str | None]
    version: Mapped[int] = mapped_column(Integer, server_default="1")
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))
    # V2's `label_generation_code` port: {"destination": {"1": "nap", ...},
    # "source": {...}, "length_limits": {"asset_name": 20}} — position maps
    # split the raw location on "." (1-based) into extra placeholder
    # tokens; length_limits truncate named values. See labels/generate/values.py.
    generation_rules: Mapped[dict] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb"))
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("label_templates.id", ondelete="CASCADE"))
    schema_version: Mapped[int] = mapped_column(Integer, server_default="1")
    # the parent's sample values (field key -> text); never sent to kiosks
    samples: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # a parent's DPI set; any other row's one DPI
    dpis: Mapped[list[str]] = mapped_column(
        ARRAY(Text), server_default=text("'{203,300,600}'::text[]"))
    generated_from_version: Mapped[int | None] = mapped_column(Integer)
    child_edits: Mapped[int] = mapped_column(Integer, server_default="0")
    customized: Mapped[bool] = mapped_column(server_default=text("false"))
    is_old: Mapped[bool] = mapped_column(server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    site_links: Mapped[list["LabelTemplateSite"]] = relationship(
        cascade="all, delete-orphan")

    @property
    def is_tree_parent(self) -> bool:
        return self.parent_id is None and self.schema_version >= 2


class LabelTemplateVersion(Base):
    """One saved state of a template (0102): its design or code and, on a
    parent, its samples. Keyed (template, version, child_edits): a parent's
    or older row's saves are (version, 0); a child's are (the parent
    version it was generated from, its edits on top), shown `v7.2`.
    `summary` says what changed; `note` is the author's, added later."""
    __tablename__ = "label_template_versions"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    template_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("label_templates.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer)
    child_edits: Mapped[int] = mapped_column(Integer, server_default="0")
    design: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    code: Mapped[str | None]
    samples: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    summary: Mapped[str] = mapped_column(server_default="")
    note: Mapped[str] = mapped_column(server_default="")
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class LabelFont(Base):
    """A TrueType font in the label font library: `name` is the Zebra
    object name it is installed under on the printer's E: drive
    (Install Fonts on Labels → Printers). Soft-deleted; the partial
    unique index on (name) WHERE deleted_at IS NULL lives in 0060.

    `family`/`weight` place the file in one of the label builder's
    families (serversherpa.labels.fonts; one active file per pair, 0101).
    `resident` is Zebra's own Swiss 721 (TT0003M_.TTF): never pushed to a
    printer or served to a browser, and without a file (`storage_key` NULL,
    `size_bytes` 0) until one is uploaded for its metrics. `source_url` is
    where `seed-label-fonts` downloaded the file."""
    __tablename__ = "label_fonts"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    name: Mapped[str] = mapped_column(CITEXT)
    display_name: Mapped[str] = mapped_column(server_default="")
    storage_key: Mapped[str | None]
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    content_type: Mapped[str] = mapped_column(server_default="font/ttf")
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    family: Mapped[str | None]
    weight: Mapped[str | None]
    resident: Mapped[bool] = mapped_column(Boolean, default=False,
                                           server_default=text("false"))
    source_url: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    deleted_at: Mapped[datetime | None]


class LabelImage(Base):
    """A static image in the label builder's image library (ID badge
    templates, 0104): a template's image element references one by id, so
    a design copied into every version and DPI child stays small.
    `storage_key` is the original upload, stored uncropped; `width` and
    `height` are its pixel size. Soft-deleted: an element whose image is
    deleted prints nothing."""
    __tablename__ = "label_images"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    name: Mapped[str]
    storage_key: Mapped[str]
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    mime: Mapped[str]
    size_bytes: Mapped[int] = mapped_column(Integer)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    deleted_at: Mapped[datetime | None]


class LabelTemplateSite(Base):
    """One row per template-site assignment; no rows = global template."""
    __tablename__ = "label_template_sites"

    template_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("label_templates.id", ondelete="CASCADE"),
        primary_key=True)
    site_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("sites.id", ondelete="CASCADE"), primary_key=True)


class LabelGenerationRun(Base):
    """The label-worker's queue (same shape as ReportRun/ImportJob): the
    API creates rows, `label-worker` claims them with FOR UPDATE SKIP
    LOCKED and renders every asset on the initiative for each requested
    label type into `generated_labels`. One active (queued/running) run
    per initiative — enforced by a partial unique index (migration 0055)."""
    __tablename__ = "label_generation_runs"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    initiative_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("initiatives.id"))
    label_types: Mapped[list[str]] = mapped_column(ARRAY(Text))
    regenerate_existing: Mapped[bool] = mapped_column(server_default=text("false"))
    status: Mapped[str] = mapped_column(server_default="queued")
    cancel_requested: Mapped[bool] = mapped_column(server_default=text("false"))
    current_label_type: Mapped[str | None]
    current_item: Mapped[str | None]
    total: Mapped[int] = mapped_column(Integer, server_default="0")
    processed: Mapped[int] = mapped_column(Integer, server_default="0")
    generated: Mapped[int] = mapped_column(Integer, server_default="0")
    skipped: Mapped[int] = mapped_column(Integer, server_default="0")
    errors: Mapped[int] = mapped_column(Integer, server_default="0")
    error_summary: Mapped[dict] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb"))
    error_details: Mapped[list] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb"))
    error: Mapped[str | None]
    requested_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("people.id"))
    notify: Mapped[bool] = mapped_column(server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    worker_id: Mapped[str | None]
    heartbeat_at: Mapped[datetime | None]
    # type key -> template uuid (text). The operator's per-type override
    # of select_template's auto-match (migration 0056); enqueue_run
    # validates it at write time, the runner re-checks at process time
    # since a template can be deactivated in between.
    template_overrides: Mapped[dict] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb"))
    # the printer DPI this run generates for (0103): it uses only templates
    # at that DPI, and its labels replace only that DPI's labels
    dpi_key: Mapped[str] = mapped_column(server_default="300")


class GeneratedLabel(Base):
    """One row per (entity, initiative, label_type, dpi_key) — regenerating
    replaces the row (upsert); each DPI keeps its own (0103). `values`
    holds the values the label was printed from. A label whose server, crate
    or move has changed since, or whose template has a newer version, is out
    of date: labels/generate/staleness.py works that out from `values` and
    `template_version` when labels are read, so the API can answer stale for
    a row whose `stale` column is false. Nothing sets the column to true
    today; one that is still counts, and generating again clears it."""
    __tablename__ = "generated_labels"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    entity_type: Mapped[str]
    entity_id: Mapped[uuid.UUID]
    initiative_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("initiatives.id"))
    label_type: Mapped[str]
    template_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("label_templates.id"))
    template_version: Mapped[int] = mapped_column(Integer)
    language_key: Mapped[str]
    dpi_key: Mapped[str]
    size_key: Mapped[str]
    code: Mapped[str]
    values: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("label_generation_runs.id"))
    generated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    stale: Mapped[bool] = mapped_column(server_default=text("false"))


class LabelRefresh(Base):
    """One asset whose location was updated on an initiative, waiting for
    `label-worker` to generate its labels again (0141,
    labels/generate/refresh.py). The edit adds the row, the worker deletes
    it. An asset can have more than one: an edit during a refresh adds its
    own row rather than wait for the worker's lock on the first."""
    __tablename__ = "label_refresh_queue"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    initiative_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("initiatives.id", ondelete="CASCADE"))
    asset_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class ReportDefinition(Base):
    """The Reports page's Available tab: a named report type + default
    section options. System rows are seeded and cannot be deleted."""
    __tablename__ = "report_definitions"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    name: Mapped[str] = mapped_column(CITEXT)
    description: Mapped[str] = mapped_column(server_default="")
    report_type: Mapped[str]
    options: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    is_system: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    archived_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class ReportRun(Base):
    """One generation of a report: queued by the API, executed by the
    report-worker, stored in Spaces + attached to the initiative."""
    __tablename__ = "report_runs"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    definition_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("report_definitions.id"))
    report_type: Mapped[str]
    # nullable since migration 0052: Site & Move Survey may target a
    # partner + manually chosen sites with no initiative at all
    initiative_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("initiatives.id"))
    options: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    status: Mapped[str] = mapped_column(server_default="queued")
    error: Mapped[str | None]
    requested_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("people.id"))
    requested_rank: Mapped[int] = mapped_column(Integer, server_default="0")
    notify: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    storage_key: Mapped[str | None]
    attachment_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("attachments.id"))
    filename: Mapped[str | None]
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    # migration 0140: how many times a worker has claimed it (reports/jobs.py)
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class Notification(Base):
    """Per-person in-app inbox row. Written only via notifications/inbox.py
    notify(); future channels (email…) fan out from that function."""
    __tablename__ = "notifications"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("people.id"))
    kind: Mapped[str]
    title: Mapped[str]
    body: Mapped[str] = mapped_column(server_default="")
    link: Mapped[str | None]
    payload: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    read_at: Mapped[datetime | None]
    dismissed_at: Mapped[datetime | None]
    push_snoozed_until: Mapped[datetime | None]    # migration 0131: no push until then


class NotificationLog(Base):
    """One notification or email decision (migration 0110), written by
    notifications/delivery_log.py record() in the caller's transaction. The
    links are ON DELETE SET NULL so the trail outlives the rows it describes;
    the log-service retention pass deletes rows older than the Logging
    setting local_max_age_days. Carries ids and codes, never an email
    address or a message body. `channel` accepts text and push in the
    database for later; the writer only accepts inbox and email."""

    __tablename__ = "notification_log"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    event: Mapped[str]
    channel: Mapped[str]
    person_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    notification_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("notifications.id", ondelete="SET NULL"))
    outbox_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("email_outbox.id", ondelete="SET NULL"))
    kind: Mapped[str | None]               # notification kind, or the email template
    category: Mapped[str | None]
    reason: Mapped[str | None]             # a reason code, not prose
    detail: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    process: Mapped[str | None]            # the writing process (db_logging name)


class NotificationHeld(Base):
    """One notification email held for its recipient's summary (migration 0111):
    it is not rendered or queued until the summary goes out, so this row only
    points at the inbox row. Deleted once handled, sent in the summary or dropped
    with a logged reason; the history lives in notification_log. A person's
    deletion takes their rows along, and a deleted notification leaves the row
    with its link cleared so the summary can drop it with a reason. `held_at` is
    set by the writer, not by the column: a transaction's now() is frozen (see
    delivery_log.record)."""

    __tablename__ = "notification_held"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("people.id", ondelete="CASCADE"))
    notification_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("notifications.id", ondelete="SET NULL"))
    kind: Mapped[str]
    category: Mapped[str]
    reason: Mapped[str]                    # the schedule state that held it
    held_at: Mapped[datetime]

    __table_args__ = (
        CheckConstraint("reason IN ('quiet_hours', 'inactive_day')",
                        name="ck_notification_held_reason"),
        Index("notification_held_person_idx", "person_id", "held_at"),
    )


class PushRegistration(Base):
    """One device's push registration (migration 0131): its provider token and
    the hash of the per-device secret it uses to refresh or remove the row.
    A device's or person's deletion takes the row along."""

    __tablename__ = "push_registrations"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    device_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("devices.id", ondelete="CASCADE"), unique=True)
    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("people.id", ondelete="CASCADE"))
    platform: Mapped[str]
    provider: Mapped[str]
    token: Mapped[str] = mapped_column(unique=True)
    secret_hash: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    last_sent_at: Mapped[datetime | None]
    last_error: Mapped[str | None]

    __table_args__ = (
        CheckConstraint("platform IN ('android', 'ios')",
                        name="ck_push_registrations_platform"),
        CheckConstraint("provider IN ('fcm', 'apns')",
                        name="ck_push_registrations_provider"),
        Index("push_registrations_person_idx", "person_id"),
    )


class PushOutbox(Base):
    """One push message waiting to go out, or handled (migration 0131). A
    notification has at most one queued row per message type."""

    __tablename__ = "push_outbox"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    notification_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("notifications.id", ondelete="CASCADE"))
    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("people.id", ondelete="CASCADE"))
    send_at: Mapped[datetime]
    reason: Mapped[str]                    # new | snooze | clear
    state: Mapped[str]                     # queued | sent | dropped | failed
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    last_error: Mapped[str | None]
    message_type: Mapped[str]              # notification | clear
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    handled_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint("reason IN ('new', 'snooze', 'clear')", name="ck_push_outbox_reason"),
        CheckConstraint("state IN ('queued', 'sent', 'dropped', 'failed')",
                        name="ck_push_outbox_state"),
        CheckConstraint("message_type IN ('notification', 'clear')",
                        name="ck_push_outbox_message_type"),
        Index("push_outbox_one_queued_idx", "notification_id", "message_type", unique=True,
              postgresql_where=text("state = 'queued'")),
        Index("push_outbox_state_send_idx", "state", "send_at"),
    )


# The things a watch can point at (migration 0113). At most one is set; none is an
# Everything watch. The wiki columns hold the wiki's own watches, a person's on a library,
# folder or page, which the wiki's routes and fan-out read and write (migration 0116 moved
# them in from wiki_watches); the watch API accepts initiatives, sites, trucks and devices
# until groups and /me take the wiki ones too.
_WATCH_THINGS = ("initiative_id", "site_id", "truck_id", "device_id",
                 "wiki_space_id", "wiki_node_id")
_WATCH_THING_COUNT = f"num_nonnulls({', '.join(_WATCH_THINGS)})"


class NotificationWatch(Base):
    """A person's, or a notification group's, subscription to one thing, or to chosen
    event types everywhere (migration 0113). Exactly one of `person_id` and `group_id`,
    and at most one thing column: none is an Everything watch, which must name its
    `kinds`. On a thing, empty `kinds` means every type that applies to it. One row per
    subscriber and thing (the unique index counts NULLs as equal, so a second Everything
    watch collides). A deleted subscriber or thing takes its watches along; a deleted
    creator only clears `created_by`."""

    __tablename__ = "notification_watches"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    person_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="CASCADE"))
    group_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("notification_groups.id", ondelete="CASCADE"))
    initiative_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("initiatives.id", ondelete="CASCADE"))
    site_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("sites.id", ondelete="CASCADE"))
    truck_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("trucks.id", ondelete="CASCADE"))
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("devices.id", ondelete="CASCADE"))
    wiki_space_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("wiki_spaces.id", ondelete="CASCADE"))
    wiki_node_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("wiki_nodes.id", ondelete="CASCADE"))
    kinds: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'::text[]"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    __table_args__ = (
        CheckConstraint("(person_id IS NULL) <> (group_id IS NULL)",
                        name="ck_notification_watches_subscriber"),
        CheckConstraint(f"{_WATCH_THING_COUNT} <= 1", name="ck_notification_watches_one_thing"),
        CheckConstraint(f"{_WATCH_THING_COUNT} = 1 OR cardinality(kinds) > 0",
                        name="ck_notification_watches_everything_kinds"),
        Index("uq_notification_watches_target", "person_id", "group_id", *_WATCH_THINGS,
              unique=True, postgresql_nulls_not_distinct=True),
        Index("ix_notification_watches_group_id", "group_id"),
        *(Index(f"ix_notification_watches_{column}", column,
                postgresql_where=text(f"{column} IS NOT NULL"))
          for column in _WATCH_THINGS),
    )


class AssetWatch(Base):
    """A person's watch on one asset, set on the asset itself (`initiative_id` null) or on an
    initiative it is on (migration 0121). It waits for one condition, the asset's next update
    (`next_update`) or a status (`status`, which names it), and ends once that happens.
    `baseline` is the snapshot of the asset taken when the watch was set or last changed
    (notifications/asset_watches.py `snapshot`), and `created_at` is when. One row per person,
    asset and place (the unique index counts NULLs as equal, so a second watch on the asset
    itself collides). A deleted person, asset or initiative takes its watches along."""

    __tablename__ = "asset_watches"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("people.id", ondelete="CASCADE"))
    asset_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"))
    initiative_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("initiatives.id", ondelete="CASCADE"))
    condition: Mapped[str]
    status: Mapped[str | None]
    baseline: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    __table_args__ = (
        CheckConstraint("condition IN ('next_update', 'status')",
                        name="ck_asset_watches_condition"),
        CheckConstraint("(condition = 'status') = (status IS NOT NULL)",
                        name="ck_asset_watches_status"),
        Index("uq_asset_watches_target", "person_id", "asset_id", "initiative_id",
              unique=True, postgresql_nulls_not_distinct=True),
    )


class NotificationEvent(Base):
    """Something that happened, waiting to be turned into notifications (migration 0113).
    notifications/events.announce() adds a row in the caller's transaction and never
    commits, so an event can't outlive a rolled-back change; the notification worker's
    sweep sends the rows still waiting (`sent_at` null), oldest first, and stamps
    `sent_at`. The subject is what it is about; `reaches` lists the other things whose
    watchers hear it, as `{type, id}` objects. `person_ids` and `group_ids` are the people
    and groups the announcing code names, and `watchers` says whether watches apply.
    `item` holds the title, line and link. `attempts` counts the sweeps that have failed on
    the event (migration 0114), so the sweep can take the ones that failed least first and an
    event that always fails can't block newer ones. The actor and the status rule clear when
    their rows go, so an event outlives both."""

    __tablename__ = "notification_events"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    kind: Mapped[str]
    subject_type: Mapped[str]
    subject_id: Mapped[uuid.UUID]
    reaches: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    person_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), server_default=text("'{}'::uuid[]"))
    group_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), server_default=text("'{}'::uuid[]"))
    watchers: Mapped[bool] = mapped_column(server_default=text("true"))
    rule_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("status_rules.id", ondelete="SET NULL"))
    item: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    sent_at: Mapped[datetime | None]
    attempts: Mapped[int] = mapped_column(server_default=text("0"))

    __table_args__ = (
        Index("ix_notification_events_waiting", "id", postgresql_where=text("sent_at IS NULL")),
        Index("ix_notification_events_sent_at", "sent_at"),
    )


class WikiSpace(Base):
    """A wiki space: a top-level, separately permissioned collection of
    pages and files (e.g. "Ops Guides"). `key` is the URL slug."""
    __tablename__ = "wiki_spaces"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    key: Mapped[str] = mapped_column(CITEXT, unique=True)
    name: Mapped[str]
    description: Mapped[str | None]
    icon: Mapped[str | None]
    color: Mapped[str | None]
    home_node_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("wiki_nodes.id", ondelete="SET NULL"))
    # phase 2/3 knobs (readers_can_comment, require_approval,
    # review_interval_months, allow_public_links)
    settings: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    archived_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint("key ~ '^[a-z0-9][a-z0-9-]{1,39}$'",
                        name="wiki_spaces_key_check"),
    )


class WikiNode(Base):
    """The tree: one row per folder, page, or file. `path` holds ancestor
    ids (root first, excluding self) so a subtree query is `path @>
    ARRAY[:id]`; it's maintained by the API on create/move, not the DB."""
    __tablename__ = "wiki_nodes"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    space_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("wiki_spaces.id", ondelete="CASCADE"))
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("wiki_nodes.id", ondelete="CASCADE"))
    path: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), server_default=text("'{}'"))
    kind: Mapped[str]                      # 'folder' | 'page' | 'file'
    title: Mapped[str]
    position: Mapped[float] = mapped_column(Float, server_default="0")
    inherit_permissions: Mapped[bool] = mapped_column(server_default=text("true"))
    # private: only the author (created_by) and developers can see this
    # node and everything inside it (wiki/permissions.py, migration 0084)
    is_private: Mapped[bool] = mapped_column(server_default=text("false"))
    # printing: null inherits from the nearest ancestor with a value, then
    # the library's allow_printing setting
    allow_printing: Mapped[bool | None]
    owner_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    deleted_at: Mapped[datetime | None]
    deleted_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    # a subtree soft-deleted together shares one batch id so it restores together
    deleted_batch: Mapped[uuid.UUID | None]
    search_tsv: Mapped[str | None] = mapped_column(TSVECTOR)
    # review cycle (phase 2): review_interval_months null = no scheduled
    # review; next_review_at is derived from last_reviewed_at + that
    # interval (or set directly on first schedule); review_notified_for
    # is the due date the reminders job last notified for, so it doesn't
    # re-notify every run while a review stays overdue.
    review_interval_months: Mapped[int | None]
    next_review_at: Mapped[datetime | None]
    last_reviewed_at: Mapped[datetime | None]
    last_reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    review_notified_for: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint("kind IN ('folder','page','file')",
                        name="wiki_nodes_kind_check"),
        CheckConstraint("char_length(title) BETWEEN 1 AND 200",
                        name="wiki_nodes_title_length_check"),
    )


class WikiPage(Base):
    """1:1 with a page node. `ydoc`/`draft_json`/`draft_text` are the live
    shared draft, written by the collab server on every store; the
    content a reader sees is `published_version_id`'s row."""
    __tablename__ = "wiki_pages"

    node_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("wiki_nodes.id", ondelete="CASCADE"), primary_key=True)
    ydoc: Mapped[bytes | None] = mapped_column(BYTEA)
    # none_as_null: a bare JSONB type stores Python None as a JSON 'null'
    # literal (still non-NULL); draft_json is absent until the first store.
    draft_json: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    draft_text: Mapped[str | None]
    draft_updated_at: Mapped[datetime | None]
    draft_updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    published_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("wiki_page_versions.id", ondelete="SET NULL"))
    has_unpublished_changes: Mapped[bool] = mapped_column(server_default=text("false"))
    last_autosave_version_at: Mapped[datetime | None]
    # one of wiki.doc_types.DOC_TYPES, or null; shown on an exported PDF's cover
    doc_type: Mapped[str | None]


class WikiPageVersion(Base):
    """A snapshot of a page's content: autosaved periodically, or written
    on publish/restore/import. `version_no` is per-node, 1..n."""
    __tablename__ = "wiki_page_versions"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    node_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("wiki_nodes.id", ondelete="CASCADE"))
    version_no: Mapped[int] = mapped_column(Integer)
    title: Mapped[str]
    content_json: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    content_text: Mapped[str | None]
    kind: Mapped[str]                      # 'autosave'|'published'|'restored'|'imported'|'submitted'
    note: Mapped[str | None]               # publish change note
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    __table_args__ = (
        CheckConstraint(
            "kind IN ('autosave','published','restored','imported','submitted')",
            name="wiki_page_versions_kind_check"),
    )


class WikiFile(Base):
    """1:1 with a file node — the per-file row pointing at its current
    version."""
    __tablename__ = "wiki_files"

    node_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("wiki_nodes.id", ondelete="CASCADE"), primary_key=True)
    current_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("wiki_file_versions.id", ondelete="SET NULL"))
    description: Mapped[str] = mapped_column(server_default="")


class WikiFileVersion(Base):
    """An uploaded revision of a file: the object, its preview (native
    render or converted PDF), and any extracted text for search."""
    __tablename__ = "wiki_file_versions"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    node_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("wiki_nodes.id", ondelete="CASCADE"))
    version_no: Mapped[int] = mapped_column(Integer)
    storage_key: Mapped[str]
    filename: Mapped[str]
    content_type: Mapped[str]
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str | None]
    preview_kind: Mapped[str]              # 'native' | 'pdf' | 'none'
    preview_key: Mapped[str | None]        # converted PDF, when preview_kind='pdf'
    preview_status: Mapped[str] = mapped_column(server_default="pending")
    text_extract: Mapped[str | None]
    extract_status: Mapped[str] = mapped_column(server_default="pending")
    note: Mapped[str | None]
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    __table_args__ = (
        CheckConstraint("preview_kind IN ('native','pdf','none')",
                        name="wiki_file_versions_preview_kind_check"),
        CheckConstraint(
            "preview_status IN ('pending','ready','failed','skipped')",
            name="wiki_file_versions_preview_status_check"),
        CheckConstraint(
            "extract_status IN ('pending','ready','failed','skipped')",
            name="wiki_file_versions_extract_status_check"),
    )


class WikiPageAsset(Base):
    """An image or attachment embedded in a page's body (not a tree item
    of its own). Readable by anyone who can view the page."""
    __tablename__ = "wiki_page_assets"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    node_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("wiki_nodes.id", ondelete="CASCADE"))
    storage_key: Mapped[str]
    filename: Mapped[str]
    content_type: Mapped[str]
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    deleted_at: Mapped[datetime | None]


class WikiGrant(Base):
    """Space membership or a node-level override. `node_id` null means a
    space-level grant. Unique on (space_id, node_id, principal_type,
    principal_id) with `coalesce()` standing in for NULL so 'everyone'/
    'internal' rows (principal_id null) still dedupe correctly."""
    __tablename__ = "wiki_grants"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    space_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("wiki_spaces.id", ondelete="CASCADE"))
    node_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("wiki_nodes.id", ondelete="CASCADE"))
    # 'everyone' | 'internal' | 'role' | 'access_group' | 'person' | 'client' | 'partner'
    principal_type: Mapped[str]
    # role name, or uuid as text; null for 'everyone'/'internal'
    principal_id: Mapped[str | None]
    level: Mapped[str]                     # 'view' | 'edit' | 'manage'
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    __table_args__ = (
        CheckConstraint(
            "principal_type IN ('everyone','internal','role','access_group',"
            "'person','client','partner')",
            name="wiki_grants_principal_type_check"),
        CheckConstraint("level IN ('view','edit','manage')",
                        name="wiki_grants_level_check"),
    )


class WikiFavorite(Base):
    """A person's starred node, for a quick-access list."""
    __tablename__ = "wiki_favorites"

    person_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("people.id", ondelete="CASCADE"), primary_key=True)
    node_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("wiki_nodes.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class WikiJob(Base):
    """Queued background wiki work (file preview render, text extract,
    trash purge). The API only creates rows and serves status; a
    separate worker claims queued rows and does the processing."""
    __tablename__ = "wiki_jobs"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    # 'file_preview'|'file_extract'|'purge'|'reminders'|'export'|'retention'
    kind: Mapped[str]
    node_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("wiki_nodes.id", ondelete="SET NULL"))
    file_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("wiki_file_versions.id", ondelete="SET NULL"))
    payload: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    status: Mapped[str] = mapped_column(server_default="queued")
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    error: Mapped[str | None]
    result: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    started_at: Mapped[datetime | None]
    progress_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint("kind IN ('file_preview','file_extract','purge','reminders','export',"
                        "'retention')",
                        name="wiki_jobs_kind_check"),
        CheckConstraint("status IN ('queued','running','done','failed')",
                        name="wiki_jobs_status_check"),
    )


class WikiComment(Base):
    """A page comment: page-level, or an inline thread anchored to a
    `commentThread` mark in the doc (`anchor=True`, mark id = this row's
    `thread_id`). `thread_id` is the first comment's own id (a reply
    copies its parent thread's value) — not a foreign key, since the
    first comment in a thread sets it to its own id on insert."""
    __tablename__ = "wiki_comments"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    node_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("wiki_nodes.id", ondelete="CASCADE"))
    thread_id: Mapped[uuid.UUID]
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("wiki_comments.id", ondelete="CASCADE"))
    anchor: Mapped[bool] = mapped_column(server_default=text("false"))
    body: Mapped[dict] = mapped_column(JSONB)
    author_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    edited_at: Mapped[datetime | None]
    deleted_at: Mapped[datetime | None]
    resolved_at: Mapped[datetime | None]
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))


class WikiTemplate(Base):
    """A page starting point: the four `is_builtin` rows (SOP, How-to
    guide, Troubleshooting, Meeting notes) are global (`space_id` null);
    a space manager may also add space-scoped ones."""
    __tablename__ = "wiki_templates"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    space_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("wiki_spaces.id", ondelete="CASCADE"))
    name: Mapped[str]
    description: Mapped[str] = mapped_column(server_default="")
    icon: Mapped[str] = mapped_column(server_default="")
    content_json: Mapped[dict] = mapped_column(JSONB)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    is_builtin: Mapped[bool] = mapped_column(server_default=text("false"))

    __table_args__ = (
        CheckConstraint("char_length(name) BETWEEN 1 AND 120",
                        name="wiki_templates_name_length_check"),
    )


class WikiReview(Base):
    """A page's review/approval request: `version_id` is the `submitted`
    snapshot under review. At most one `pending` review per node at a
    time (partial unique index on `node_id`)."""
    __tablename__ = "wiki_reviews"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    node_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("wiki_nodes.id", ondelete="CASCADE"))
    version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("wiki_page_versions.id", ondelete="CASCADE"))
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    note: Mapped[str] = mapped_column(server_default="")
    status: Mapped[str] = mapped_column(server_default="pending")
    decided_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    decided_at: Mapped[datetime | None]
    decision_note: Mapped[str] = mapped_column(server_default="")
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    __table_args__ = (
        CheckConstraint("status IN ('pending','approved','rejected','withdrawn')",
                        name="wiki_reviews_status_check"),
    )


class WikiShareLink(Base):
    """A public, unauthenticated read-only link to one page or file node.
    Only `token_hash` (sha256) is stored — the raw token is shown once, on
    creation. Requires the node's manage level and the space's
    `allow_public_links` setting to create; `GET /wiki/public/{token}`
    checks `revoked_at`/`expires_at` at request time."""
    __tablename__ = "wiki_share_links"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    node_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("wiki_nodes.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(unique=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    expires_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]
    view_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    last_viewed_at: Mapped[datetime | None]


class WikiHelpLink(Base):
    """Maps a portal/kiosk route context (e.g. `portal:/bulk/time`) to the
    wiki page that explains it. `GET /wiki/help?context=` matches the
    longest registered prefix."""
    __tablename__ = "wiki_help_links"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()"))
    context: Mapped[str] = mapped_column(unique=True)
    node_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("wiki_nodes.id", ondelete="CASCADE"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("people.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    __table_args__ = (
        CheckConstraint("char_length(context) BETWEEN 1 AND 300",
                        name="wiki_help_links_context_length_check"),
    )


class WikiPageView(Base):
    """One row per (page, viewer, day) — upserted on each view, `count`
    incremented. No surrogate id: both FKs are ON DELETE CASCADE, so the
    row simply disappears with either side. Retained 365 days by the
    worker's daily sweep."""
    __tablename__ = "wiki_page_views"

    node_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("wiki_nodes.id", ondelete="CASCADE"), primary_key=True)
    person_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("people.id", ondelete="CASCADE"), primary_key=True)
    viewed_on: Mapped[date] = mapped_column(Date, primary_key=True)
    count: Mapped[int] = mapped_column(Integer)


class WikiSearchLog(Base):
    """One row per wiki search, for the "searches with no results"
    analytics view. `person_id` is ON DELETE SET NULL — the log outlives
    whoever ran the search. Retained 90 days by the worker's daily sweep."""
    __tablename__ = "wiki_search_log"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    person_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    query: Mapped[str]
    result_count: Mapped[int] = mapped_column(Integer)
    at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class SignInFailure(Base):
    """One failed sign-in attempt from a client address (migration 0126).
    Ten within a rolling hour trip an `AddressBlock`; rows older than an
    hour are pruned on every write (`security.address_blocks`)."""
    __tablename__ = "sign_in_failures"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    address: Mapped[str]
    route: Mapped[str]
    at: Mapped[datetime] = mapped_column(server_default=text("now()"))

    __table_args__ = (
        Index("ix_sign_in_failures_address_at", "address", "at"),
        Index("ix_sign_in_failures_at", "at"),
    )


class AddressBlock(Base):
    """An address blocked from signing in, one row per address ever
    blocked (migration 0126). The row is kept after the block ends so the
    escalation ladder (1 h, 6 h, 12 h, 24 h, permanent) can resume; `level`
    0 means an admin cleared it. See `security.address_blocks`."""
    __tablename__ = "address_blocks"

    address: Mapped[str] = mapped_column(primary_key=True)
    level: Mapped[int] = mapped_column(SmallInteger)
    permanent: Mapped[bool] = mapped_column(server_default=text("false"))
    blocked_at: Mapped[datetime]
    ends_at: Mapped[datetime | None]
    first_blocked_at: Mapped[datetime]
    times_blocked: Mapped[int] = mapped_column(Integer)
    failure_count: Mapped[int] = mapped_column(Integer)
    last_route: Mapped[str]
    cleared_at: Mapped[datetime | None]
    cleared_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    made_permanent_at: Mapped[datetime | None]
    made_permanent_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"))
    # Attempts this block turned away with a 429, and the latest one's time
    # (migration 0127); both reset when a new block trips.
    attempts_while_blocked: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    last_attempt_at: Mapped[datetime | None]


# Register the learning and project-plan models on Base.metadata (they import
# Base from here).
import serversherpa.learning.models  # noqa: F401
import serversherpa.matching_rules.models  # noqa: F401
import serversherpa.plans.models  # noqa: F401
