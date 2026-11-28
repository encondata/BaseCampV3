"""Wake-up signal for the scan-matching worker. A writer of `raw_scans` runs
`pg_notify('ss_raw_scans', '')` on its own session, so Postgres delivers it
only if that transaction commits. The signal carries no content: the worker
re-reads `raw_scans` itself.

`WakeListener` is the worker's side: one LISTEN connection that cuts the
idle wait short. The worker's poll stays the safety net, so a listen
connection that is missing or lost only makes the worker slower."""

import asyncio
import contextlib
import logging
import time

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.notifications import live

log = logging.getLogger(__name__)

CHANNEL = "ss_raw_scans"

RECONNECT_SECONDS = 30.0   # least time between two attempts to open the listen connection
HEALTH_SECONDS = 15.0      # an idle listen connection is checked this often
HEALTH_TIMEOUT = 10.0
CLOSE_TIMEOUT = 5.0


async def signal_raw_scans(db: AsyncSession) -> None:
    """Queue a wake-up for the scan worker on the caller's transaction.
    Never commits: the NOTIFY goes out when (and only if) the caller's
    commit does."""
    await db.execute(text("SELECT pg_notify(:ch, '')"), {"ch": CHANNEL})


class WakeListener:
    """The scan worker's LISTEN connection on `ss_raw_scans`. Driven from the
    worker loop (no background task): `ensure()` opens, checks and reopens
    the connection; `wait()` sleeps until a signal or the timeout."""

    def __init__(self) -> None:
        self._conn = None
        self._lost = False
        self._event = asyncio.Event()
        self._last_attempt: float | None = None
        self._last_check = 0.0
        self._warned = False     # one WARNING per outage, one INFO when it ends

    @property
    def connected(self) -> bool:
        conn = self._conn
        return conn is not None and not self._lost and not conn.is_closed()

    def clear(self) -> None:
        """Forget a pending signal. Called before a pass, so a signal that
        arrives during the pass still ends the wait after it."""
        self._event.clear()

    async def wait(self, timeout: float) -> bool:
        """True if signaled (or already signaled), False on timeout."""
        try:
            await asyncio.wait_for(self._event.wait(), timeout)
        except TimeoutError:
            return False
        return True

    def _on_notify(self, _conn, _pid, _channel, _payload) -> None:
        self._event.set()

    def _on_terminated(self, conn) -> None:
        if conn is self._conn:
            self._lost = True

    async def ensure(self) -> bool:
        """Keep the connection up: check a live one now and then, reopen a
        lost one at most every RECONNECT_SECONDS. Never raises; returns
        `connected`."""
        try:
            await self._ensure()
        except Exception:   # the poll covers for any failure here
            log.exception("scan worker wake-up connection check failed")
            with contextlib.suppress(Exception):
                await self._drop()
        return self.connected

    async def _ensure(self) -> None:
        now = time.monotonic()
        if self._conn is not None:
            if self.connected and now - self._last_check >= HEALTH_SECONDS:
                self._last_check = now
                if not await self._healthy():
                    self._lost = True
            if not self.connected:
                self._warn("scan worker wake-up connection lost; scans are picked up by the "
                           "regular check until it is back")
                await self._drop()
        if self._conn is not None:
            return
        if self._last_attempt is not None and now - self._last_attempt < RECONNECT_SECONDS:
            return
        self._last_attempt = now
        try:
            await self._connect()
        except Exception:  # noqa: BLE001 - any failure means poll and retry later
            self._warn("scan worker wake-up connection could not be opened; scans are "
                       "picked up by the regular check instead",
                       exc_info=True)
            return
        self._last_check = now
        if self._warned:
            log.info("scan worker wake-up connection is back")
            self._warned = False
        # A scan saved before LISTEN started sent its signal to no one.
        self._event.set()

    def _warn(self, message: str, **kwargs) -> None:
        if not self._warned:
            log.warning(message, **kwargs)
            self._warned = True

    async def _connect(self) -> None:
        conn = await live.connect_raw("-wake")
        try:
            await conn.add_listener(CHANNEL, self._on_notify)
        except BaseException:
            conn.terminate()
            raise
        self._lost = False
        self._conn = conn
        conn.add_termination_listener(self._on_terminated)

    async def _healthy(self) -> bool:
        try:
            await asyncio.wait_for(self._conn.execute("SELECT 1"), HEALTH_TIMEOUT)
        except Exception:  # noqa: BLE001 - any failure means reconnect
            return False
        return True

    async def _drop(self) -> None:
        conn, self._conn = self._conn, None
        self._lost = False
        if conn is None or conn.is_closed():
            return
        try:
            await asyncio.wait_for(conn.close(), CLOSE_TIMEOUT)
        except Exception:  # noqa: BLE001 - a close that fails is aborted instead
            conn.terminate()
        except BaseException:   # cancelled mid-close: never leave it open
            conn.terminate()
            raise

    async def close(self) -> None:
        """Close the connection. Safe to call twice."""
        await self._drop()
