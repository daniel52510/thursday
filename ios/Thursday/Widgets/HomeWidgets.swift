import AppIntents
import SwiftUI
import WidgetKit

/// The home screen and StandBy widgets (phase 2c, 2026-12-24), in the Live Activity's look: Talk (one tap to her; on
/// a stand, straight into stand mode), Today (alarm, timers, weather, what's next) and Music (the Mac's player).
/// StandBy shows small widgets in its stacks; they ask THURSDAY every 15 minutes, and the app redraws them sooner
/// whenever what they show changes.

struct SnapshotEntry: TimelineEntry {
    let date: Date
    let snapshot: WidgetSnapshot
    var stale = false  // the Mac couldn't be reached: the last answer
}

struct SnapshotProvider: TimelineProvider {
    func placeholder(in context: Context) -> SnapshotEntry { .init(date: .now, snapshot: .sample) }

    func getSnapshot(in context: Context, completion: @escaping (SnapshotEntry) -> Void) {
        if context.isPreview { return completion(.init(date: .now, snapshot: WidgetLink.cache ?? .sample)) }
        Task { completion(await current()) }
    }

    func getTimeline(in context: Context, completion: @escaping (Timeline<SnapshotEntry>) -> Void) {
        Task {
            let entry = await current()
            // Redrawn as a timer runs out or the next event starts, and asked again in 15 minutes.
            var moments: [Date] = entry.snapshot.timers.map(\.ends)
            if let start = entry.snapshot.eventStart { moments.append(start) }
            let soon: Date = .now.addingTimeInterval(15 * 60)
            let later: [Date] = moments.filter { $0 > .now && $0 < soon }
            let entries = [entry] + later.sorted().map { SnapshotEntry(date: $0, snapshot: entry.snapshot, stale: entry.stale) }
            completion(Timeline(entries: entries, policy: .after(.now + 15 * 60)))
        }
    }

    private func current() async -> SnapshotEntry {
        if let fresh = await WidgetLink.fetch() { return .init(date: .now, snapshot: fresh) }
        return .init(date: .now, snapshot: WidgetLink.cache ?? WidgetSnapshot(), stale: true)
    }
}

extension WidgetSnapshot {
    static var sample: WidgetSnapshot {
        var s = WidgetSnapshot()
        s.alarm = Calendar.current.date(bySettingHour: 6, minute: 30, second: 0, of: .now + 86400)
        s.title = "Says"
        s.artist = "Nils Frahm"
        s.connected = true
        s.playing = true
        s.temps = "38° → 51°"
        s.weatherNote = "Rain today"
        s.event = "Dentist"
        s.eventTime = "2:30"
        return s
    }
}

// MARK: - Talk

struct TalkWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "ThursdayTalk", provider: SnapshotProvider()) { entry in
            TalkView(snapshot: entry.snapshot).containerBackground(Palette.ground, for: .widget)
        }
        .configurationDisplayName("Talk")
        .description("One tap to THURSDAY. In StandBy it opens stand mode.")
        .supportedFamilies([.systemSmall, .accessoryCircular])
    }
}

struct TalkView: View {
    let snapshot: WidgetSnapshot
    @Environment(\.widgetFamily) private var family
    // No container background: StandBy (or the lock screen), where the phone sits on its stand.
    @Environment(\.showsWidgetContainerBackground) private var home

    var body: some View {
        Group {
            if family == .accessoryCircular {
                ZStack {
                    AccessoryWidgetBackground()
                    Image(systemName: "waveform").font(.system(size: 20, weight: .semibold))
                    if snapshot.thought { Circle().frame(width: 7, height: 7).offset(x: 14, y: -14) }
                }
            } else {
                VStack(alignment: .leading, spacing: 0) {
                    HStack(alignment: .top) {
                        Image("Planet").resizable().scaledToFit().frame(width: 62)
                        Spacer(minLength: 0)
                        if snapshot.thought { Circle().fill(Palette.amber).frame(width: 9, height: 9) }
                    }
                    Spacer(minLength: 6)
                    Text("THURSDAY").font(.system(size: 11, weight: .semibold)).kerning(2.2).foregroundStyle(Palette.ink)
                    Text(snapshot.thought ? "She has a thought" : home ? "Tap to talk" : "Tap for the stand")
                        .font(.system(size: 14, weight: .medium))
                        .foregroundStyle(snapshot.thought ? Palette.amber : Palette.muted)
                }
            }
        }
        .widgetURL(URL(string: home ? "thursday://voice" : "thursday://stand"))
    }
}

// MARK: - Today

struct TodayWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "ThursdayToday", provider: SnapshotProvider()) { entry in
            TodayView(entry: entry).containerBackground(Palette.ground, for: .widget)
        }
        .configurationDisplayName("Today")
        .description("Your next alarm, timers, the weather and what's next.")
        .supportedFamilies([.systemSmall, .systemMedium, .accessoryRectangular])
    }
}

struct TodayView: View {
    let entry: SnapshotEntry
    @Environment(\.widgetFamily) private var family

    private var s: WidgetSnapshot { entry.snapshot }
    private var alarm: Date? { s.alarm.flatMap { $0 > entry.date && $0.timeIntervalSince(entry.date) < 86400 ? $0 : nil } }
    private var event: Bool { !s.event.isEmpty && (s.eventStart ?? .distantFuture) > entry.date }

    var body: some View {
        Group {
            switch family {
            case .accessoryRectangular: compact
            case .systemMedium:
                HStack(alignment: .top, spacing: 14) {
                    VStack(alignment: .leading, spacing: 8) { header; clockRows; Spacer(minLength: 0) }
                    VStack(alignment: .leading, spacing: 8) { dayRows; Spacer(minLength: 0) }
                }
            default:
                VStack(alignment: .leading, spacing: 7) { header; clockRows; dayRows; Spacer(minLength: 0) }
            }
        }
        .widgetURL(URL(string: "thursday://voice"))
    }

    private var header: some View {
        Text(entry.date, format: .dateTime.weekday(.wide))
            .font(.system(size: 11, weight: .semibold)).kerning(1.6).textCase(.uppercase)
            .foregroundStyle(entry.stale ? Palette.muted : Palette.signal)
    }

    @ViewBuilder private var clockRows: some View {
        if let alarm { Row(icon: "alarm.fill") { Text(alarm, style: .time) } }
        ForEach(s.timers.prefix(2), id: \.self) { t in
            if t.done || t.ends <= entry.date {
                Row(icon: "timer", tint: Palette.orange) { Text("\(t.label.isEmpty ? "Timer" : t.label) done") }
            } else {
                Row(icon: "timer") {
                    HStack(spacing: 4) {
                        Text(timerInterval: entry.date...t.ends, countsDown: true).monospacedDigit()
                        if !t.label.isEmpty { Text(t.label).foregroundStyle(Palette.muted) }
                    }
                }
            }
        }
    }

    @ViewBuilder private var dayRows: some View {
        if !s.temps.isEmpty {
            Row(icon: s.weatherNote.hasPrefix("Rain") ? "cloud.rain.fill" : "sun.max.fill") {
                VStack(alignment: .leading, spacing: 1) {
                    Text(s.temps)
                    Text(s.weatherNote).font(.system(size: 11, weight: .medium)).foregroundStyle(Palette.muted)
                }
            }
        }
        if event {
            Row(icon: "calendar") {
                VStack(alignment: .leading, spacing: 1) {
                    Text(s.eventTime)
                    Text(s.event).font(.system(size: 11, weight: .medium)).foregroundStyle(Palette.muted).lineLimit(1)
                }
            }
        } else if alarm == nil && s.timers.isEmpty && s.temps.isEmpty {
            Text("Nothing else today").font(.system(size: 13, weight: .medium)).foregroundStyle(Palette.muted)
        }
    }

    /// The lock screen: one line each, tinted by iOS.
    private var compact: some View {
        VStack(alignment: .leading, spacing: 1) {
            if let t = s.timers.first(where: { !$0.done && $0.ends > entry.date }) {
                Label { Text(timerInterval: entry.date...t.ends, countsDown: true) } icon: { Image(systemName: "timer") }
            }
            if let alarm { Label { Text(alarm, style: .time) } icon: { Image(systemName: "alarm.fill") } }
            if event { Text("\(s.eventTime) \(s.event)").lineLimit(1) }
            if !s.temps.isEmpty { Text(s.temps) }
        }
        .font(.system(size: 13, weight: .medium))
    }
}

struct Row<Content: View>: View {
    let icon: String
    var tint = Palette.ink
    @ViewBuilder let content: Content
    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 7) {
            Image(systemName: icon).font(.system(size: 11, weight: .semibold)).foregroundStyle(Palette.muted).frame(width: 14)
            content
        }
        .font(.system(size: 14, weight: .semibold))
        .foregroundStyle(tint)
        .lineLimit(1)
    }
}

// MARK: - Music

struct MusicWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "ThursdayMusic", provider: SnapshotProvider()) { entry in
            MusicView(snapshot: entry.snapshot).containerBackground(Palette.ground, for: .widget)
        }
        .configurationDisplayName("Music")
        .description("What's playing on your Mac, with play, pause and next.")
        .supportedFamilies([.systemSmall, .systemMedium])
    }
}

/// The music widget's buttons; they run in the widget and tell THURSDAY directly.
struct WidgetMusicIntent: AppIntent {
    static var title: LocalizedStringResource = "Control the music"
    @Parameter(title: "Action") var action: String

    init() {}
    init(action: String) { self.action = action }

    func perform() async throws -> some IntentResult {
        await WidgetLink.music(action)
        try? await Task.sleep(for: .milliseconds(700))  // the player catches up before the widget asks again
        return .result()
    }
}

struct MusicView: View {
    let snapshot: WidgetSnapshot
    @Environment(\.widgetFamily) private var family

    private var song: Bool { snapshot.connected && !snapshot.title.isEmpty }

    var body: some View {
        let buttons = HStack(spacing: 10) {
            Button(intent: WidgetMusicIntent(action: snapshot.playing ? "pause" : "resume")) {
                Image(systemName: snapshot.playing ? "pause.fill" : "play.fill").font(.system(size: 15, weight: .bold))
                    .foregroundStyle(Palette.ground).frame(width: 38, height: 38).background(Circle().fill(Palette.ink))
            }
            .buttonStyle(.plain)
            Button(intent: WidgetMusicIntent(action: "next")) {
                Image(systemName: "forward.fill").font(.system(size: 13, weight: .bold))
                    .foregroundStyle(Palette.ink).frame(width: 38, height: 38).background(Circle().fill(Palette.ink.opacity(0.12)))
            }
            .buttonStyle(.plain)
        }
        VStack(alignment: .leading, spacing: 3) {
            HStack {
                Image(systemName: "music.note").font(.system(size: 12, weight: .semibold)).foregroundStyle(Palette.muted)
                Spacer()
                if family == .systemMedium { buttons }
            }
            Spacer(minLength: 4)
            Text(song ? snapshot.title : snapshot.connected ? "Nothing playing" : "Music is off")
                .font(.system(size: 15, weight: .semibold)).foregroundStyle(Palette.ink).lineLimit(2)
            if song && !snapshot.artist.isEmpty {
                Text(snapshot.artist).font(.system(size: 12, weight: .medium)).foregroundStyle(Palette.muted).lineLimit(1)
            }
            if family != .systemMedium && snapshot.connected { Spacer(minLength: 6); buttons }
        }
    }
}
