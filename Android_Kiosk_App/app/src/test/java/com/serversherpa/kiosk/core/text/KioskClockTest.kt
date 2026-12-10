package com.serversherpa.kiosk.core.text

import java.time.Instant
import java.time.ZoneId
import org.junit.Assert.assertEquals
import org.junit.Test

/** kiosk/src/lib/clock.ts: every kiosk time is on a 24-hour clock with a leading zero, never AM/PM. */
class KioskClockTest {
    private val utc = ZoneId.of("UTC")

    @Test fun timeIsHoursAndMinutesOnA24HourClock() {
        assertEquals("13:05", KioskClock.time(Instant.parse("2026-12-10T13:05:09Z"), utc))
        assertEquals("07:04", KioskClock.time(Instant.parse("2026-12-10T07:04:00Z"), utc))
        assertEquals("00:00", KioskClock.time(Instant.parse("2026-12-10T00:00:00Z"), utc))
        assertEquals("12:30", KioskClock.time(Instant.parse("2026-12-10T12:30:00Z"), utc))
    }

    @Test fun theTimeIsInTheGivenZone() {
        assertEquals("21:30", KioskClock.time(Instant.parse("2026-12-10T03:30:00Z"), ZoneId.of("America/Chicago")))
    }
}
