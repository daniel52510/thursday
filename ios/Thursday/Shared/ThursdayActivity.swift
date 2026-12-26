import ActivityKit
import AppIntents
import Foundation

/// Voice mode on the lock screen, in the Dynamic Island and in StandBy (phase 2b, 2026-12-24): her state and the line
/// that matters right now (her sentence while she speaks, his words while she listens). Shared by the app, which
/// starts and updates it from native voice (NativeVoice), and the widget extension, which draws it.
struct ThursdayActivity: ActivityAttributes {
    struct ContentState: Codable, Hashable {
        /// listening, thinking, speaking, wake (a stand waiting for "Hey THURSDAY"), idle; waiting (this phone listens for
        /// "Hey THURSDAY"), paused (it can't right now), offline (the Mac is gone)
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
        var dj: Bool = false            // that music is a set THURSDAY mixes (DJ mode): it can be ended, not paused
        var next: String = ""           // the song she mixes in next
        var mixing: Bool = false        // she's mixing into it now
        var thought: Bool = false       // she has something for him (the dot)
        var levels: [Int] = []          // the bars, 0 to 10, from his voice or hers (CardWave); empty: at rest
        var turn: Int = 0               // moves on with each thing she does: the tiny ring's colours go one step round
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
    /// Listening for "Hey THURSDAY" on this phone; set by the app as it launches.
    nonisolated(unsafe) static var startListening: (() async throws -> Void)?
}

/// Starts listening for "Hey THURSDAY" without opening the app: a Shortcuts action, so an automation can do it (charging at
/// night, CarPlay, arriving home), and the card's button after something stopped it. AudioRecordingIntent is what lets
/// an app that's closed or behind the lock screen turn the microphone on; the Live Activity is the condition.
struct StartListeningIntent: AudioRecordingIntent, LiveActivityIntent {
    static let title: LocalizedStringResource = "Start listening"
    static let description = IntentDescription("Listens for “Hey THURSDAY” on this iPhone, also while it’s locked.")
    func perform() async throws -> some IntentResult {
        try await VoiceIntents.startListening?()
        return .result()
    }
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

/// Ends THURSDAY's DJ set. Its own button: to the Mac "pause" means this too, and a pause that can't resume would mislead.
struct EndSetIntent: LiveActivityIntent {
    static var title: LocalizedStringResource = "End set"
    func perform() async throws -> some IntentResult {
        await VoiceIntents.handler?("set-end")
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
