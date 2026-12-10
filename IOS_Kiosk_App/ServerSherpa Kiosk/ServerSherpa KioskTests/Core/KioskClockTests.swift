import Foundation
import Testing
@testable import ServerSherpa_Kiosk

/// kiosk/src/lib/clock.ts: every kiosk time is on a 24-hour clock with a leading zero, never AM/PM.
struct KioskClockTests {
    private let utc = TimeZone(identifier: "UTC")!
    private func at(_ iso: String) -> Date { ISO8601DateFormatter().date(from: iso)! }

    @Test func timeIsHoursAndMinutesOnA24HourClock() {
        #expect(KioskClock.time(at("2026-12-10T13:05:09Z"), timeZone: utc) == "13:05")
        #expect(KioskClock.time(at("2026-12-10T07:04:00Z"), timeZone: utc) == "07:04")
        #expect(KioskClock.time(at("2026-12-10T00:00:00Z"), timeZone: utc) == "00:00")
        #expect(KioskClock.time(at("2026-12-10T12:30:00Z"), timeZone: utc) == "12:30")
    }

    @Test func timeWithSecondsAddsTheSeconds() {
        #expect(KioskClock.timeWithSeconds(at("2026-12-10T13:05:09Z"), timeZone: utc) == "13:05:09")
        #expect(KioskClock.timeWithSeconds(at("2026-12-10T00:00:07Z"), timeZone: utc) == "00:00:07")
    }

    @Test func theTimeIsInTheGivenZone() {
        let chicago = TimeZone(identifier: "America/Chicago")!
        #expect(KioskClock.time(at("2026-12-10T03:30:00Z"), timeZone: chicago) == "21:30")
    }
}
