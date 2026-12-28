"""system_config readers. Defaults mirror migration 0024's seeds so a
missing row never breaks a caller; the DB row's keys win on conflict."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# The wiki's standard confidentiality statement for an exported PDF's cover
# (defined here, not in wiki/statement.py, which reads this module).
DEFAULT_CONFIDENTIALITY_STATEMENT = (
    "CONFIDENTIAL — This document contains proprietary information of Cumulus "
    "Solutions Group. It is intended solely for authorized recipients and may not "
    "be copied, distributed or disclosed without written permission.")

# System settings › Branding's company name until an admin sets one: the
# company an ID badge names for staff (labels/people_badge.py).
DEFAULT_COMPANY_NAME = "Cumulus Solutions Group"

DEFAULTS: dict[str, dict] = {
    "logging": {
        "mode": "local",
        "local_max_rows_per_process": 20000,
        "local_max_age_days": 14,
        "remote_buffer_rows": 10000,
        "min_level": "INFO",
        "transport": "loki",
        "loki": {"url": "", "username": "", "password": "",
                 "tenant_id": ""},
        "syslog": {"host": "", "port": 514, "protocol": "udp"},
    },
    "admin": {
        "read_only": False,
        "read_only_message": "",
        "pause_workers": False,
        "banner_enabled": False,
        "banner_message": "",
    },
    # 2FA policy flags plus the password expiry policy (To-Do #32).
    # password_expiry_since is server-set: the moment the switch was last
    # turned on; the expiry clock never reaches back before it.
    "security": {
        "two_factor_enabled": False,
        "two_factor_required": False,
        "password_expiry_enabled": False,
        "password_expiry_days": 90,
        "password_history_count": 3,
        "password_expiry_since": None,
    },
    # Makes / Models spec lookup (Claude). Field groups decide what the
    # worker asks for; auto_apply fills BLANK fields only (never knowledge).
    "ai_lookup": {
        "background_enabled": False,
        "auto_apply": False,
        "fields_specs": True,
        "fields_mounting": False,
        "fields_knowledge": False,
        "retry_after_days": 90,
        "effort": "medium",            # low | medium | high (spec_lookup.provider)
    },
    # System settings › Labels: whether editing an asset's source or
    # destination location queues a new label for it.
    "labels": {"auto_generate_on_location_update": False},
    # Developer › System Config › Email: while the switch is on, every outgoing
    # email goes to this one address instead (mail/test_inbox.py).
    "email": {"test_inbox_enabled": False, "test_inbox_address": ""},
    # Wiki-wide settings, edited by wiki administrators (wiki/statement.py).
    "wiki": {"confidentiality_statement": DEFAULT_CONFIDENTIALITY_STATEMENT},
    # The company staff ID badges name and show (labels/people_badge.py):
    # company_logo_key is a stored object (the cleanup sweep keeps it).
    "branding": {"company_name": DEFAULT_COMPANY_NAME, "company_logo_key": None},
    # Learning portal policy (learning/settings.py). A null number means the
    # rule is off: general codes never expire, documents stay valid, nothing
    # is purged. email_text overrides a learning email's subject and intro,
    # keyed by kind (invite, reminder, complete, new_version, link):
    # {kind: {lang: {"subject": str, "intro": str}}}.
    "learning": {
        "code_max_failures": 10, "code_lockout_seconds": 900,
        "ip_limit": 30, "ip_window_seconds": 300, "global_limit": 300,
        "general_code_days": None,
        "default_validity_days": None,
        "invite_offset_days": 7, "invite_time": "08:00",
        "reminder_offsets": [5, 3], "due_offset_days": 2,
        "retention_days": None,
        "brand_line": "",
        "email_text": {},
        "languages": ["en"],
    },
    # Company notification settings (notifications/company.py), edited by
    # admins and above. `defaults` are the Inbox, Email and Push switches a person
    # follows until they change their own, per configurable category (account
    # security is always on, so it has none); `critical_kinds` are the
    # notification types an admin marked critical. The security kinds are
    # always critical in code and are never stored here.
    "notifications": {
        "defaults": {category: {"inbox": True, "email": True, "push": False}
                     for category in ("approvals", "reports", "wiki", "learning",
                                      "initiatives", "assets", "plans", "trucks",
                                      "devices", "status_rules", "bulk_actions")},
        "critical_kinds": [],
    },
    # Project plans (plans/settings.py): the calendar a new plan copies (MS
    # Project's Standard calendar) plus every other key a plan inherits live
    # unless it overrides it. completion: subtasks cascade|block|none,
    # predecessors block|warn|none. reminders.overdue: daily|once|off;
    # send_time is plan-local HH:MM. Written only by routes/system.py.
    "project_plans": {
        "calendar": {
            "week": {
                "mon": [["08:00", "12:00"], ["13:00", "17:00"]],
                "tue": [["08:00", "12:00"], ["13:00", "17:00"]],
                "wed": [["08:00", "12:00"], ["13:00", "17:00"]],
                "thu": [["08:00", "12:00"], ["13:00", "17:00"]],
                "fri": [["08:00", "12:00"], ["13:00", "17:00"]],
                "sat": [],
                "sun": [],
            },
            "exceptions": [],
            "hours_per_day": 8, "hours_per_week": 40, "days_per_month": 20,
            "default_start": "08:00", "default_end": "17:00",
        },
        "honor_constraints": True,
        "critical_slack_days": 0,
        "default_task_mode": "auto",
        "default_duration": "1d",
        "show_times": False,
        "completion": {"subtasks": "cascade", "predecessors": "block"},
        "reminders": {
            "enabled": True, "offsets_days": [3, 1], "on_due_day": True,
            "overdue": "daily", "send_time": "08:00",
            "use_finish_without_deadline": False,
            "notify_on_assign": True, "overdue_to_owner": True,
            "email_assignees": True,
        },
    },
}


def _merged(section: str, row_data: dict | None) -> dict:
    base = dict(DEFAULTS.get(section, {}))
    if row_data:
        base.update(row_data)
    return base


async def read_section(db: AsyncSession, section: str) -> dict:
    from serversherpa.db.models import SystemConfig

    row = await db.get(SystemConfig, section)
    return _merged(section, row.data if row is not None else None)


def read_section_sync(engine, section: str) -> dict:
    """Same merge over a sync engine — for the log handler's flusher
    thread, which must never touch the async event loop."""
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT data FROM system_config WHERE section = :s"),
            {"s": section}).fetchone()
    return _merged(section, row[0] if row is not None else None)
