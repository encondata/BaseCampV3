import Foundation

/// The kiosk's times, all on a 24-hour clock with a leading zero (07:04, 13:05, 00:00), never AM/PM,
/// whatever the device's region. kiosk/src/lib/clock.ts.
enum KioskClock {
    /// "14:02": the Time Clock's punches and header clock, "synced 14:02", "Session ends … at 14:02",
    /// the Rolodex's offline banner.
    static func time(_ date: Date, timeZone: TimeZone = .current) -> String {
        formatted(date, "HH:mm", timeZone)
    }

    /// "14:02:09": a Troubleshooting command result's time.
    static func timeWithSeconds(_ date: Date, timeZone: TimeZone = .current) -> String {
        formatted(date, "HH:mm:ss", timeZone)
    }

    private static func formatted(_ date: Date, _ pattern: String, _ timeZone: TimeZone) -> String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = timeZone
        formatter.dateFormat = pattern
        return formatter.string(from: date)
    }
}
