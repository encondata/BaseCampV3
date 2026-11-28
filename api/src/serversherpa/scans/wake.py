"""Wake-up signal for the scan-matching worker. A writer of `raw_scans` runs
`pg_notify('ss_raw_scans', '')` on its own session, so Postgres delivers it
only if that transaction commits. The signal carries no content: the worker
re-reads `raw_scans` itself."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

CHANNEL = "ss_raw_scans"


async def signal_raw_scans(db: AsyncSession) -> None:
    """Queue a wake-up for the scan worker on the caller's transaction.
    Never commits: the NOTIFY goes out when (and only if) the caller's
    commit does."""
    await db.execute(text("SELECT pg_notify(:ch, '')"), {"ch": CHANNEL})
