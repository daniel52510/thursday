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
            TalkView(snapshot: entry.snapshot).containerBackground(for: .widget) {
                Horizon(moon: entry.snapshot.thought ? Palette.amber : Palette.ink)
            }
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
                VStack(alignment: .leading, spacing: 10) {
                    if !home { Mark(size: 64) }  // StandBy leaves out the background, and the planet with it
                    Text(snapshot.thought ? "She has\na thought" : home ? "Tap to talk" : "Open\nthe stand")
                        .font(Look.serif(25)).lineSpacing(-2)
                        .foregroundStyle(snapshot.thought ? Palette.amber : Palette.ink)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: home ? .topLeading : .leading)
            }
        }
        .widgetURL(URL(string: home ? "thursday://voice" : "thursday://stand"))
    }
}

/// The stand's horizon as the Talk widget's background: the edge of her planet, and her moon on it.
struct Horizon: View {
    let moon: Color

    var body: some View {
        GeometryReader { box in
            let w = box.size.width, r = w * 0.95, top = box.size.height * 0.6, at = 20 * Double.pi / 180
            ZStack {
                Palette.ground
                ZStack {
                    Circle().fill(Palette.signal)
                    Circle().inset(by: 12).stroke(Palette.band, lineWidth: 6)
                    Circle().inset(by: 29).stroke(Palette.band, lineWidth: 9)
                }
                .frame(width: r * 2, height: r * 2)
                .position(x: w / 2, y: top + r)
                Circle().fill(moon).frame(width: 13, height: 13)
                    .overlay(Circle().stroke(Palette.ground, lineWidth: 4).frame(width: 17, height: 17))
                    .position(x: w / 2 + r * sin(at), y: top + r - r * cos(at))
            }
        }
        .accessibilityHidden(true)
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

    /// Something with a time, soonest-to-matter first: the first is shown big, the others as lines.
    private struct Item: Hashable {
        enum When: Hashable { case text(String), countdown(Date) }
        var when: When
        var name: String
        var hot = false
    }

    private var items: [Item] {
        var all: [Item] = s.timers.prefix(2).map { t in
            let name = t.label.isEmpty ? "Timer" : t.label.prefix(1).uppercased() + t.label.dropFirst(), over = t.done || t.ends <= entry.date
            return .init(when: over ? .text("Done") : .countdown(t.ends), name: name, hot: over)
        }
        if let alarm { all.append(.init(when: .text(alarm.formatted(Clock.format)), name: "Alarm")) }
        if event { all.append(.init(when: .text(s.eventTime), name: s.event)) }
        if !s.temps.isEmpty { all.append(.init(when: .text(s.temps), name: s.weatherNote)) }
        return all
    }

    @ViewBuilder private func when(_ item: Item) -> some View {
        switch item.when {
        case .text(let text): Text(text)
        case .countdown(let ends): Text(timerInterval: min(entry.date, ends)...ends, countsDown: true)
        }
    }

    var body: some View {
        Group {
            switch family {
            case .accessoryRectangular: compact
            case .systemMedium:
                HStack(spacing: 18) {
                    hero.frame(width: 118, alignment: .leading)
                    lines(Array(items.dropFirst().prefix(4))).frame(maxWidth: .infinity)
                }
            default:
                VStack(alignment: .leading, spacing: 0) {
                    hero
                    Spacer(minLength: 6)
                    lines(Array(items.dropFirst().prefix(2)))
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            }
        }
        .widgetURL(URL(string: "thursday://voice"))
    }

    private var hero: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 5) {
                Text(entry.date, format: .dateTime.weekday(.wide))
                if entry.stale { Image(systemName: "wifi.slash").font(.system(size: 10, weight: .semibold)).accessibilityLabel("Not up to date") }
            }
            .font(Look.small).foregroundStyle(Palette.muted)
            if let first = items.first {
                when(first).font(Look.serif(44)).kerning(-1.1).minimumScaleFactor(0.55)
                    .foregroundStyle(first.hot ? Palette.orange : Palette.ink)
                    .frame(height: 42)
                Text(first.name).font(Look.small).foregroundStyle(Palette.muted)
            } else {
                Text("Nothing else today").font(Look.serif(24)).foregroundStyle(Palette.ink).lineLimit(2).padding(.top, 4)
            }
        }
        .lineLimit(1)
    }

    private func lines(_ some: [Item]) -> some View {
        VStack(alignment: .leading, spacing: family == .systemMedium ? 8 : 3) {
            ForEach(Array(some.enumerated()), id: \.element) { i, item in
                if i > 0 && family == .systemMedium { Hairline() }
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    if family == .systemMedium {
                        Text(item.name).foregroundStyle(Palette.muted)
                        Spacer(minLength: 4)
                        when(item).foregroundStyle(item.hot ? Palette.orange : Palette.ink).multilineTextAlignment(.trailing).layoutPriority(1)
                    } else {
                        when(item).foregroundStyle(item.hot ? Palette.orange : Palette.ink).layoutPriority(1)
                        Text(item.name).foregroundStyle(Palette.muted)
                    }
                }
                .font(Look.small).lineLimit(1).minimumScaleFactor(0.8)
            }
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

    private var title: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(song ? Look.title(snapshot.title) : snapshot.connected ? "Nothing playing" : "Music is off")
                .font(Look.serif(family == .systemMedium ? 26 : 21)).foregroundStyle(Palette.ink).lineLimit(2).minimumScaleFactor(0.85)
            if song && !snapshot.artist.isEmpty {
                Text(snapshot.artist).font(Look.small).foregroundStyle(Palette.muted).lineLimit(1)
            }
        }
    }

    private func buttons(_ size: CGFloat) -> some View {
        HStack(spacing: 10) {
            RoundButton(intent: WidgetMusicIntent(action: snapshot.playing ? "pause" : "resume"), icon: snapshot.playing ? "pause.fill" : "play.fill",
                        label: snapshot.playing ? "Pause" : "Play", size: size)
            RoundButton(intent: WidgetMusicIntent(action: "next"), icon: "forward.fill", label: "Next song", size: size, main: false)
        }
    }

    var body: some View {
        if family == .systemMedium {
            HStack(spacing: 16) {
                title
                Spacer(minLength: 0)
                if snapshot.connected { buttons(50) }
            }
            .frame(maxHeight: .infinity)
        } else {
            VStack(alignment: .leading, spacing: 0) {
                title
                Spacer(minLength: 6)
                if snapshot.connected { buttons(42) }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        }
    }
}
