import Foundation
import Testing
@testable import ServerSherpa_Kiosk

/// The "Session ends …" line behind the signed-in person's name in the top bar.
struct SessionEndsTextTests {
    private let utc = TimeZone(identifier: "UTC")!
    private let us = Locale(identifier: "en_US")

    @Test func theEndUsesA24HourClock() {
        #expect(sessionEndsText("2026-12-10T20:11:00Z", timeZone: utc, locale: us) == "Session ends Dec 10, 2026 at 20:11")
        #expect(sessionEndsText("2026-12-10T08:05:00.250Z", timeZone: utc, locale: us) == "Session ends Dec 10, 2026 at 08:05")
    }

    @Test func aValueThatDoesNotParseShowsNothing() {
        #expect(sessionEndsText("soon", timeZone: utc, locale: us) == nil)
    }
}
