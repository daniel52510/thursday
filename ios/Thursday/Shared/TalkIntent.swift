import AppIntents

/// Straight to her (2026-12-24): Siri, Shortcuts, the Control Center and Lock Screen control, and the Action button
/// on iPhones that have one. It opens the app straight into voice mode in a new chat, as the Talk widget does. In both
/// targets: the widget extension shows the control, and iOS runs the intent in the app (openAppWhenRun).
struct TalkIntent: AppIntent {
    static let title: LocalizedStringResource = "Talk to THURSDAY"
    static let description = IntentDescription("Opens THURSDAY straight into voice mode, already listening.")
    static let openAppWhenRun = true

    @MainActor
    func perform() async throws -> some IntentResult {
        VoiceIntents.openVoice("#voice")
        return .result()
    }
}
