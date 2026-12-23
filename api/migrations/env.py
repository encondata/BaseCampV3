"""Alembic environment. Reads the database URL from application Settings
(env vars / repo-root .env) so credentials never live in alembic.ini.

A deploy migrates while the old version still answers requests and works through scans, so:

- Each migration commits on its own. In one transaction for the whole release, the first
  migration's table locks were held while the next one waited for another table, and a request
  that had read that table and wanted the first one deadlocked with it.
- No statement waits for a lock longer than LOCK_TIMEOUT. Every request behind a waiting ALTER
  TABLE waits too, so a long transaction somewhere must not stop the whole app.

A run that fails keeps the migrations it finished; running it again goes on from there. `ss-stack
up` tries three times. A migration that changes several busy tables commits after each one
(0138 is the example)."""

import sys
from pathlib import Path

from alembic import context
from sqlalchemy import pool

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from serversherpa.config import get_settings  # noqa: E402
from serversherpa.db import tls  # noqa: E402

config = context.config

# No SQLAlchemy models yet — autogenerate support comes when models land.
target_metadata = None

LOCK_TIMEOUT = "5s"


def run_migrations_offline() -> None:
    """Emit SQL to stdout instead of executing (alembic upgrade --sql)."""
    context.configure(
        url=get_settings().sync_database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        transaction_per_migration=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    settings = get_settings()
    # a managed database: verify-full against its CA (empty otherwise)
    engine = tls.create_sync_engine(settings.sync_database_url, settings,
                                    poolclass=pool.NullPool)
    with engine.connect() as connection:
        connection.exec_driver_sql(f"SET lock_timeout = '{LOCK_TIMEOUT}'")
        connection.commit()     # for the whole session; Alembic begins its own transactions
        context.configure(connection=connection, target_metadata=target_metadata,
                          transaction_per_migration=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
