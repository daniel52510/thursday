import Foundation

/// A time as the stand shows it: "7:58", or "19:58" where the phone uses 24 hours. Never AM or PM, and no leading zero
/// on a 12-hour clock (which .dateTime with the AM/PM left out would add).
enum Clock {
    static var format: Date.VerbatimFormatStyle {
        let locale = Locale.autoupdatingCurrent
        let twelve = locale.hourCycle == .oneToTwelve || locale.hourCycle == .zeroToEleven
        return .init(format: twelve ? "\(hour: .defaultDigits(clock: .twelveHour, hourCycle: .oneBased)):\(minute: .twoDigits)"
                                    : "\(hour: .twoDigits(clock: .twentyFourHour, hourCycle: .zeroBased)):\(minute: .twoDigits)",
                     locale: locale, timeZone: .autoupdatingCurrent, calendar: .autoupdatingCurrent)
    }
}
