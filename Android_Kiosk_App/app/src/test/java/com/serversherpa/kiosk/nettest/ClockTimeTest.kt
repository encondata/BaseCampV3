package com.serversherpa.kiosk.nettest

import java.time.Instant
import java.time.ZoneId
import org.junit.Assert.assertEquals
import org.junit.Test

/** "Turns off at 15:45": the turn-off time is on a 24-hour clock. */
class ClockTimeTest {
    @Test fun theTurnOffTimeUsesA24HourClock() {
        val utc = ZoneId.of("UTC")
        assertEquals("15:45", clockTime(Instant.parse("2026-12-10T15:45:30Z").toEpochMilli(), utc))
        assertEquals("09:05", clockTime(Instant.parse("2026-12-10T09:05:00Z").toEpochMilli(), utc))
    }
}
