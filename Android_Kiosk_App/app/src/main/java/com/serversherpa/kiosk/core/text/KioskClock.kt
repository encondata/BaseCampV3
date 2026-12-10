package com.serversherpa.kiosk.core.text

import java.time.Instant
import java.time.ZoneId
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter
import java.util.Locale

/** The kiosk's times, all on a 24-hour clock with a leading zero (07:04, 13:05, 00:00), never
 *  AM/PM, whatever the phone's region or clock setting. kiosk/src/lib/clock.ts. */
object KioskClock {
    private val HH_MM: DateTimeFormatter = DateTimeFormatter.ofPattern("HH:mm", Locale.US)

    /** "14:02": "synced 14:02", the Time Clock's header clock and punches, the Rolodex's
     *  offline banner and a turn-off time. */
    fun time(at: ZonedDateTime): String = HH_MM.format(at)

    fun time(at: Instant, zone: ZoneId = ZoneId.systemDefault()): String = time(at.atZone(zone))
}
