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
                    shortTitle: "Talk to THURSDAY", systemImageName: "waveform")
        // The question can't be in the phrase (Apple allows only fixed choices there): Siri asks for it.
        AppShortcut(intent: AskIntent(),
                    phrases: ["Ask \(.applicationName)", "Ask \(.applicationName) a question", "Ask \(.applicationName) something",
                              "I have a question for \(.applicationName)"],
                    shortTitle: "Ask THURSDAY", systemImageName: "text.bubble")
        AppShortcut(intent: StandModeIntent(),
                    phrases: ["Put \(.applicationName) on the stand", "Start stand mode in \(.applicationName)",
                              "\(.applicationName) stand mode"],
                    shortTitle: "Stand mode", systemImageName: "dock.rectangle")
        AppShortcut(intent: StartListeningIntent(),
                    phrases: ["Start listening with \(.applicationName)", "Start listening in \(.applicationName)"],
                    shortTitle: "Start listening", systemImageName: "ear")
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

/// One question, answered by Siri without opening the app; in Shortcuts the answer can go on to the next step. Only with
/// the phone unlocked: she knows his calendar and messages, and anyone can hold the side button of a locked one.
struct AskIntent: AppIntent {
    static let title: LocalizedStringResource = "Ask THURSDAY"
    static let description = IntentDescription("Asks THURSDAY a question and says her answer, without opening the app.")
    static let authenticationPolicy: IntentAuthenticationPolicy = .requiresAuthentication

    @Parameter(title: "Question", requestValueDialog: "What do you want to ask?")
    var question: String

    static var parameterSummary: some ParameterSummary { Summary("Ask THURSDAY \(\.$question)") }

    enum Failure: Error, CustomLocalizedStringResourceConvertible {
        case slow, unreachable, login, failed
        var localizedStringResource: LocalizedStringResource {
            switch self {
            case .slow: "She hasn't answered yet. If your Mac is on, the answer will be in your chats."
            case .unreachable: "I can't reach your Mac right now."
            case .login: "Open THURSDAY on this iPhone and log in first."
            case .failed: "THURSDAY couldn't answer that. Try again."
            }
        }
    }

    func perform() async throws -> some IntentResult & ReturnsValue<String> & ProvidesDialog {
        let asked = question.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !asked.isEmpty else { throw $question.needsValueError("What do you want to ask?") }
        let began = Date(), answer = await WidgetLink.ask(asked)
        let took = Int(-began.timeIntervalSinceNow * 1000)
        switch answer {
        case .reply(let said):
            VoiceLog.write("siri: answered in \(took) ms, \(said.count) characters")  // never what was said
            return .result(value: said, dialog: "\(said)")
        case .slow: VoiceLog.write("siri: no answer after \(took) ms"); throw Failure.slow
        case .unreachable: VoiceLog.write("siri: can't reach the Mac"); throw Failure.unreachable
        case .login: VoiceLog.write("siri: no login"); throw Failure.login
        case .failed: VoiceLog.write("siri: the Mac couldn't answer"); throw Failure.failed
        }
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
