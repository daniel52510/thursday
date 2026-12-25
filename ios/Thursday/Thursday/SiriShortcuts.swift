import AppIntents

/// What Siri and the Shortcuts app know without any setup (2026-12-24). Apple requires the app's name in every phrase.
/// The music ones don't open the app: the music plays on the Mac and THURSDAY doesn't publish to Now Playing
/// (PhoneMusic), so a plain "Hey Siri, pause" doesn't reach it, and "pause THURSDAY" does.
struct ThursdayShortcuts: AppShortcutsProvider {
    static let shortcutTileColor: ShortcutTileColor = .red

    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: TalkIntent(),
                    // Not "talk to" first: Siri hears a phone call in it, and called the contact with her Twilio number
                    // (2026-12-24). It's last, for a phone without such a contact.
                    phrases: ["Start \(.applicationName) voice mode", "\(.applicationName) voice mode", "Open \(.applicationName) voice mode",
                              "Start voice mode in \(.applicationName)", "Open voice mode in \(.applicationName)",
                              "Talk to \(.applicationName)"],
                    shortTitle: "Voice mode", systemImageName: "waveform")
        AppShortcut(intent: StandModeIntent(),
                    phrases: ["Put \(.applicationName) on the stand", "Start stand mode in \(.applicationName)",
                              "\(.applicationName) stand mode"],
                    shortTitle: "Stand mode", systemImageName: "dock.rectangle")
        AppShortcut(intent: PauseMusicIntent(),
                    phrases: ["Pause \(.applicationName)", "Pause the music on \(.applicationName)", "Pause music in \(.applicationName)"],
                    shortTitle: "Pause music", systemImageName: "pause.fill")
        AppShortcut(intent: ResumeMusicIntent(),
                    phrases: ["Resume \(.applicationName)", "Resume the music on \(.applicationName)", "Play music on \(.applicationName)"],
                    shortTitle: "Resume music", systemImageName: "play.fill")
        AppShortcut(intent: SkipSongIntent(),
                    phrases: ["Next song on \(.applicationName)", "Skip this song on \(.applicationName)"],
                    shortTitle: "Next song", systemImageName: "forward.fill")
    }
}

struct StandModeIntent: AppIntent {
    static let title: LocalizedStringResource = "Put THURSDAY on the stand"
    static let description = IntentDescription("Opens stand mode, waiting for “Hey THURSDAY”.")
    static let openAppWhenRun = true

    @MainActor
    func perform() async throws -> some IntentResult {
        VoiceIntents.openVoice("#stand")
        return .result()
    }
}

struct PauseMusicIntent: AppIntent {
    static let title: LocalizedStringResource = "Pause THURSDAY's music"
    func perform() async throws -> some IntentResult { try await MusicCommand.run("pause"); return .result() }
}

struct ResumeMusicIntent: AppIntent {
    static let title: LocalizedStringResource = "Resume THURSDAY's music"
    func perform() async throws -> some IntentResult { try await MusicCommand.run("resume"); return .result() }
}

struct SkipSongIntent: AppIntent {
    static let title: LocalizedStringResource = "Next song on THURSDAY"
    func perform() async throws -> some IntentResult { try await MusicCommand.run("next"); return .result() }
}

enum MusicCommand {
    enum Failure: Error, CustomLocalizedStringResourceConvertible {
        case noAnswer
        var localizedStringResource: LocalizedStringResource { "Your Mac didn't take that. It may not be reachable." }
    }

    /// The Mac's player, and this iPhone at once when it's playing here (the stream runs a moment behind).
    static func run(_ action: String) async throws {
        await VoiceIntents.handler?("music-hush-" + action)
        guard await WidgetLink.music(action) else {
            await VoiceIntents.handler?("music-hush-undo")
            throw Failure.noAnswer
        }
        try? await Task.sleep(for: .milliseconds(700))  // the player catches up
        await VoiceIntents.handler?("music-changed")
        await WidgetLink.refresh()
    }
}
