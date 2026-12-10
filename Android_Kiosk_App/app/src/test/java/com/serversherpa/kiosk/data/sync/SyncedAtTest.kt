package com.serversherpa.kiosk.data.sync

import java.time.ZoneId
import org.junit.Assert.assertEquals
import org.junit.Test

/** "synced 22:13" on Kiosk Setup and in Settings: the time alone, on a 24-hour clock. */
class SyncedAtTest {
    private val utc = ZoneId.of("UTC")

    @Test fun theSyncedTimeUsesA24HourClock() {
        assertEquals("22:13", Sync.formatSyncedAt("2023-11-14T22:13:20Z", utc))
        assertEquals("09:05", Sync.formatSyncedAt("2023-11-14T09:05:00.123Z", utc))
        assertEquals("00:00", Sync.formatSyncedAt("2023-11-14T00:00:00Z", utc))
        assertEquals("12:30", Sync.formatSyncedAt("2023-11-14T12:30:00Z", utc))
    }

    @Test fun aValueThatDoesNotParseIsShownAsIs() {
        assertEquals("not a date", Sync.formatSyncedAt("not a date", utc))
    }
}
