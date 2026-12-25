import AlarmKit
import AppIntents
import Foundation
import SwiftUI

/// Phase 2d (2026-12-24): iOS alarms as a backup for THURSDAY's own. While the phone is on its stand, each of his
/// rings in the next day (api/alarms/upcoming) is also a system alarm, `delay` after hers; when THURSDAY rings this
/// stand, the app cancels it. So it only goes off when she couldn't: the Mac down, the Wi-Fi gone, or iOS closing the
/// app in the night. It rings through silent mode and Focus, with his alarm sound, Stop and Snooze.
/// Off the stand there are none: THURSDAY rings the speaker then, and nothing here would know to cancel them.
@available(iOS 26.0, *)
@MainActor
final class BackupAlarms {
    static let delay: TimeInterval = 90
    private let manager = AlarmManager.shared
    private var armed: [String: String]   // "alarm id@ISO time" -> the system alarm's id
    private var rang: [String: Date]      // rings THURSDAY made herself: not armed again

    struct Ring {
        let key: String
        let at: Date
        let label: String
    }

    init() {
        armed = UserDefaults.standard.dictionary(forKey: "backupAlarms") as? [String: String] ?? [:]
        rang = UserDefaults.standard.dictionary(forKey: "backupRang") as? [String: Date] ?? [:]
    }

    /// THURSDAY's rings for the next day, as system alarms; any she no longer has (turned off, skipped) go.
    func arm(_ rings: [Ring], sound: String) async {
        if manager.authorizationState == .notDetermined { _ = try? await manager.requestAuthorization() }
        guard manager.authorizationState == .authorized else { return }
        let wanted = Dictionary(rings.filter { rang[$0.key] == nil }.map { ($0.key, $0) }, uniquingKeysWith: { first, _ in first })
        let live = Set(((try? manager.alarms) ?? []).map(\.id.uuidString))
        for (key, id) in armed where wanted[key] == nil || !live.contains(id) {
            cancel(id)
            armed[key] = nil
        }
        for (key, ring) in wanted where armed[key] == nil && ring.at.addingTimeInterval(Self.delay) > .now {
            let id = UUID()
            if (try? await manager.schedule(id: id, configuration: configuration(ring, sound: sound))) != nil {
                armed[key] = id.uuidString
            }
        }
        save()
    }

    /// THURSDAY rang this stand: the backup for a ring around now isn't needed.
    func rangHere(at now: Date = .now) {
        for (key, id) in armed {
            guard let at = Self.time(of: key), abs(at.timeIntervalSince(now)) < 15 * 60 else { continue }
            cancel(id)
            armed[key] = nil
            rang[key] = at
        }
        save()
    }

    /// Off the stand: no backups.
    func disarm() {
        armed.values.forEach(cancel)
        armed = [:]
        save()
    }

    private func cancel(_ id: String) {
        if let uuid = UUID(uuidString: id) { try? manager.cancel(id: uuid) }
    }

    private func save() {
        rang = rang.filter { $0.value > .now.addingTimeInterval(-2 * 86400) }  // a couple of days is plenty
        UserDefaults.standard.set(armed, forKey: "backupAlarms")
        UserDefaults.standard.set(rang, forKey: "backupRang")
    }

    static func time(of key: String) -> Date? {
        key.split(separator: "@").last.flatMap { WidgetSnapshot.date(String($0)) }
    }

    private func configuration(_ ring: Ring, sound: String) -> AlarmManager.AlarmConfiguration<BackupMeta> {
        let alert = AlarmPresentation.Alert(
            title: LocalizedStringResource(stringLiteral: ring.label.isEmpty ? "THURSDAY" : ring.label),
            stopButton: AlarmButton(text: "Stop", textColor: .white, systemImageName: "stop.circle"),
            secondaryButton: AlarmButton(text: "Snooze", textColor: .white, systemImageName: "zzz"),
            secondaryButtonBehavior: .countdown)
        let attributes = AlarmAttributes<BackupMeta>(
            presentation: AlarmPresentation(alert: alert, countdown: .init(title: "Snoozed")),
            metadata: BackupMeta(), tintColor: Color(red: 0xE8 / 255, green: 0x45 / 255, blue: 0x3A / 255))
        return AlarmManager.AlarmConfiguration(
            countdownDuration: .init(preAlert: nil, postAlert: 9 * 60),  // Snooze: 9 minutes
            schedule: .fixed(ring.at.addingTimeInterval(Self.delay)),
            attributes: attributes,
            stopIntent: BackupStopIntent(),
            sound: AlarmSoundFile.exists(sound) ? .named(AlarmSoundFile.name(sound)) : .default)
    }
}

/// His alarm sound where iOS looks for alert sounds (Library/Sounds), saved whenever the app fetches it.
enum AlarmSoundFile {
    static func name(_ sound: String) -> String { "thursday-alarm-\(sound).wav" }

    private static func url(_ sound: String) -> URL? {
        FileManager.default.urls(for: .libraryDirectory, in: .userDomainMask).first?
            .appending(path: "Sounds").appending(path: name(sound))
    }

    static func exists(_ sound: String) -> Bool { url(sound).map { FileManager.default.fileExists(atPath: $0.path) } ?? false }

    static func save(_ data: Data, sound: String) {
        guard let url = url(sound) else { return }
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? data.write(to: url, options: .atomic)
    }
}

/// A backup alarm's Stop: THURSDAY hears it too, as if he'd said "I'm up" (when she's reachable at all).
struct BackupStopIntent: LiveActivityIntent {
    static var title: LocalizedStringResource = "Stop the alarm"
    func perform() async throws -> some IntentResult {
        await WidgetLink.post("api/alarms/dismiss")
        return .result()
    }
}
