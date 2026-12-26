import Foundation

/// The DJ set as the lock screen card shows it (GET /api/dj, 2026-12-26): the song, what's next, and whether she's mixing
/// into it. A field that's missing shows less.
public struct DJSet: Equatable, Sendable {
    public var on: Bool
    public var title = "", artist = "", art = ""
    public var next = ""
    public var mixing = false
    public var error = ""  // what the server last couldn't do, for the log
    var mixLeft: Double?  // seconds until the next song has it

    /// nil when it isn't the DJ's answer at all.
    public init?(_ json: [String: Any]) {
        guard let on = json["on"] as? Bool else { return nil }
        self.on = on
        error = json["error"] as? String ?? ""
        guard on else { return }
        let now = json["playing"] as? [String: Any]
        (title, artist) = Self.name(json["playing"])
        art = now?["art"] as? String ?? ""
        next = Self.name(json["next"]).title
        if next.isEmpty { next = Self.name((json["queue"] as? [Any])?.first).title }
        guard let mix = json["mixing"] as? [String: Any] else { return }
        mixing = true
        if let done = Self.number(mix["progress"]), let beats = Self.number(mix["beats"]), let beat = Self.number(now?["beat_period_s"]) {
            mixLeft = max(0, 1 - done) * beats * beat
        }
    }

    /// "Paper Lanterns · Mira Holt", as the card takes a song.
    public var song: String { artist.isEmpty ? title : "\(title) · \(artist)" }

    /// Seconds until it's worth asking again. A mix lasts 4 to 8 s; during one, right after it ends.
    public var lookAgain: Double {
        guard mixing else { return 4 }
        return min(4, max(0.5, (mixLeft ?? 1.7) + 0.3))
    }

    /// A song as an object, or as the "Artist - Title" the first servers sent.
    private static func name(_ any: Any?) -> (title: String, artist: String) {
        if let song = any as? [String: Any] { return (song["title"] as? String ?? "", song["artist"] as? String ?? "") }
        guard let text = any as? String else { return ("", "") }
        let parts = text.components(separatedBy: " - ")
        return parts.count > 1 ? (parts.dropFirst().joined(separator: " - "), parts[0]) : (text, "")
    }

    private static func number(_ any: Any?) -> Double? {
        guard let n = (any as? NSNumber)?.doubleValue, n.isFinite, n >= 0 else { return nil }
        return n
    }
}
