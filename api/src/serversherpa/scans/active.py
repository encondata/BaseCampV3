"""Only one scan-matching worker works at a time. Two-slot environments run a
worker in each slot against one database; lanes keep an asset's scans in
order inside one worker, not across two. The worker that holds a Postgres
session advisory lock (LOCK_KEY) is active; any other stands by and tries
again every poll.

The lock lives on a connection of its own (`notifications.live.connect_raw`),
never a pooled one: closing that connection, or losing it, frees the lock.
Advisory locks are per database, so environments and test databases never
meet."""

import asyncio
import logging

from serversherpa.notifications import live

log = logging.getLogger(__name__)

LOCK_KEY = 0x5353_5343_414E_574B     # "SSSCANWK"
CHECK_TIMEOUT = 10.0
CLOSE_TIMEOUT = 5.0


class ActiveLock:
    """The scan worker's advisory lock and the connection that holds it."""

    def __init__(self) -> None:
        self._conn = None
        self._lost = False

    @property
    def held(self) -> bool:
        """This process holds the lock on a live connection."""
        conn = self._conn
        return conn is not None and not self._lost and not conn.is_closed()

    def _on_terminated(self, conn) -> None:
        if conn is self._conn:
            self._lost = True

    async def acquire(self) -> bool:
        """Try to take the lock (True at once when already held). Never
        raises; a failed connect or query is False. A standby keeps no
        connection between tries."""
        if self.held:
            return True
        try:
            await self._drop()      # a lost connection from before
            conn = await live.connect_raw("-lock")
        except Exception:   # no lock this time; tried again next poll
            log.debug("scan worker lock connection could not be opened", exc_info=True)
            return False
        try:
            got = await asyncio.wait_for(
                conn.fetchval("SELECT pg_try_advisory_lock($1)", LOCK_KEY), CHECK_TIMEOUT)
        except Exception:   # no lock this time
            log.debug("scan worker lock query failed", exc_info=True)
            await _close(conn)
            return False
        except BaseException:   # cancelled: never leave the connection open
            conn.terminate()
            raise
        if not got:
            await _close(conn)
            return False
        self._lost = False
        self._conn = conn
        conn.add_termination_listener(self._on_terminated)
        return True

    async def check(self) -> bool:
        """`SELECT 1` on the lock connection, under CHECK_TIMEOUT. A failure
        means the lock may be gone: the connection is dropped and this is
        False. Never raises."""
        if not self.held:
            await self._drop()
            return False
        try:
            await asyncio.wait_for(self._conn.execute("SELECT 1"), CHECK_TIMEOUT)
        except Exception:   # any failure means the lock is lost
            log.debug("scan worker lock connection check failed", exc_info=True)
            await self._drop()
            return False
        return True

    async def _drop(self) -> None:
        conn, self._conn = self._conn, None
        self._lost = False
        if conn is not None:
            await _close(conn)

    async def release(self) -> None:
        """Close the connection, which frees the lock. Safe to call twice."""
        await self._drop()


async def _close(conn) -> None:
    """Close within CLOSE_TIMEOUT, else abort the connection. Never leaves
    it open, even when cancelled."""
    if conn.is_closed():
        return
    try:
        await asyncio.wait_for(conn.close(), CLOSE_TIMEOUT)
    except Exception:  # noqa: BLE001 - a close that fails is aborted instead
        conn.terminate()
    except BaseException:   # cancelled mid-close
        conn.terminate()
        raise
