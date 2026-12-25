import ActivityKit
import AppIntents
import Foundation

/// Voice mode on the lock screen, in the Dynamic Island and in StandBy (phase 2b, 2026-12-24): her state and the line
/// that matters right now (her sentence while she speaks, his words while she listens). Shared by the app, which
/// starts and updates it from native voice (NativeVoice), and the widget extension, which draws it.
struct ThursdayActivity: ActivityAttributes {
    struct ContentState: Codable, Hashable {
        /// listening, thinking, speaking, wake (a stand waiting for "Hey THURSDAY"), idle
        var state: String
        var line: String
        var stand: Bool
        // What the stand shows around the clock (the web stand's chips), kept current by the app.
        var alarm: String = ""          // the next alarm within 12 h, "6:30"
        var event: String = ""          // today's next event, "Dentist"
        var eventTime: String = ""      // "2:30"
        var timers: [Countdown] = []    // the soonest two
        var song: String = ""           // "Says · Nils Frahm" while there's music
        var playing: Bool = false       // the music is playing (not paused)
        var art: String = ""            // its cover, a file in the app group (WidgetLink.artFile)
        var thought: Bool = false       // she has something for him (the dot)
    }

    struct Countdown: Codable, Hashable {
        var label: String
        var ends: Date
        var done: Bool
    }
}

/// What the Live Activity's buttons do. They run in the app (LiveActivityIntent), which sets the handler at launch;
/// the widget extension only shows them.
enum VoiceIntents {
    nonisolated(unsafe) static var handler: ((String) async -> Void)?
    /// Opens voice mode ("#voice" or "#stand"); set by the app as it launches (Siri, Shortcuts, the control).
    @MainActor static var openVoice: (String) -> Void = { _ in }
}

struct StopIntent: LiveActivityIntent {
    static var title: LocalizedStringResource = "Stop"
    func perform() async throws -> some IntentResult {
        await VoiceIntents.handler?("stop")
        return .result()
    }
}

struct ReplyIntent: LiveActivityIntent {
    static var title: LocalizedStringResource = "Reply"
    func perform() async throws -> some IntentResult {
        await VoiceIntents.handler?("reply")
        return .result()
    }
}

/// The music line's buttons (the Mac's player, through the app).
struct MusicToggleIntent: LiveActivityIntent {
    static var title: LocalizedStringResource = "Play or pause"
    func perform() async throws -> some IntentResult {
        await VoiceIntents.handler?("music-toggle")
        return .result()
    }
}

struct MusicNextIntent: LiveActivityIntent {
    static var title: LocalizedStringResource = "Next song"
    func perform() async throws -> some IntentResult {
        await VoiceIntents.handler?("music-next")
        return .result()
    }
}
