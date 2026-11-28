"""Only one scan-matching worker works at a time. Two-slot environments run a
worker in each slot against one database; lanes keep an asset's scans in
order inside one worker, not across two. The worker that holds a Postgres
session advisory lock (LOCK_KEY) is active; any other stands by and tries
again every poll, on the same connection.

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
    """The scan worker's advisory lock and the connection that holds it (or,
    on standby, tries for it)."""

    def __init__(self) -> None:
        self._conn = None
        self._lost = False
        self._holding = False       # the lock was taken on self._conn
        self._taken = False         # the last try returned false
        self._warned = False        # one WARNING per outage, one INFO when it ends

    @property
    def _alive(self) -> bool:
        conn = self._conn
        return conn is not None and not self._lost and not conn.is_closed()

    @property
    def held(self) -> bool:
        """This process holds the lock on a live connection."""
        return self._holding and self._alive

    @property
    def reason(self) -> str:
        """"held"; "taken" (another scan worker holds the lock); or
        "unreachable" (the lock connection could not be opened, its query
        failed, or it was lost)."""
        if self.held:
            return "held"
        if self._taken and self._alive:
            return "taken"
        return "unreachable"

    def _on_terminated(self, conn) -> None:
        if conn is self._conn:
            self._lost = True

    def _unreachable(self, err: Exception) -> None:
        self._taken = False
        if not self._warned:
            log.warning("scan worker lock connection cannot be opened or its query "
                        "failed: this worker processes no scans until it opens",
                        exc_info=err)
            self._warned = True

    async def acquire(self) -> bool:
        """Try to take the lock (True at once when already held), on the
        connection kept from the last try, or a new one when there is none.
        Never raises; a failed connect or query is False."""
        if self.held:
            return True
        if not self._alive:
            await self._drop()      # a lost connection from before
            try:
                conn = await live.connect_raw("-lock")
            except Exception as err:  # noqa: BLE001 - no lock this time; tried again next poll
                self._unreachable(err)
                return False
            self._lost = False
            self._conn = conn
            conn.add_termination_listener(self._on_terminated)
        try:
            got = await asyncio.wait_for(
                self._conn.fetchval("SELECT pg_try_advisory_lock($1)", LOCK_KEY),
                CHECK_TIMEOUT)
        except Exception as err:  # noqa: BLE001 - may be broken: a new one next time
            self._unreachable(err)
            await self._drop()
            return False
        except BaseException:   # cancelled: never leave the connection open
            conn, self._conn = self._conn, None
            self._holding = False
            if conn is not None:
                conn.terminate()
            raise
        if self._warned:
            log.info("scan worker lock connection is open again")
            self._warned = False
        self._holding = bool(got)
        self._taken = not got
        return self._holding

    async def check(self) -> bool:
        """`SELECT 1` on the lock connection, under CHECK_TIMEOUT. A failure
        means the lock may be gone: the connection is dropped and this is
        False. Never raises."""
        if not self.held:
            return False
        try:
            await asyncio.wait_for(self._conn.execute("SELECT 1"), CHECK_TIMEOUT)
        except Exception as err:  # noqa: BLE001 - any failure means the lock is lost
            self._unreachable(err)
            await self._drop()
            return False
        return True

    async def _drop(self) -> None:
        conn, self._conn = self._conn, None
        self._lost = False
        self._holding = False
        if conn is not None:
            await _close(conn)

    async def release(self) -> None:
        """Close the connection, held or not (that frees the lock). Safe to
        call twice."""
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
