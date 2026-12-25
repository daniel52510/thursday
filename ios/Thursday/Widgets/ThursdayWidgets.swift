import ActivityKit
import AppIntents
import SwiftUI
import WidgetKit

@main
struct ThursdayWidgets: WidgetBundle {
    var body: some Widget {
        VoiceLiveActivity()
        TalkWidget()
        TodayWidget()
        MusicWidget()
        TalkControl()
        if #available(iOS 26.0, *) { BackupAlarmActivity() }
    }
}

/// Voice mode on the lock screen, in StandBy and in the Dynamic Island, in the web app's look: the planet, her state,
/// the line that matters now, and Reply (the cream mic) and Stop (the red X).
struct VoiceLiveActivity: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: ThursdayActivity.self) { context in
            LockView(content: context.state)
                .activityBackgroundTint(context.state.stand && context.state.state == "wake" ? Palette.night : Palette.ground)
                .activitySystemActionForegroundColor(Palette.ink)
        } dynamicIsland: { context in
            DynamicIsland {
                DynamicIslandExpandedRegion(.leading) {
                    Image("Mark").resizable().scaledToFit().frame(width: 44, height: 44)
                        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                }
                DynamicIslandExpandedRegion(.trailing) {
                    StateLabel(state: context.state.state)
                }
                DynamicIslandExpandedRegion(.bottom) {
                    VStack(alignment: .leading, spacing: 10) {
                        if !context.state.line.isEmpty {
                            Text(context.state.line).font(.system(size: 16, weight: .medium)).lineLimit(3)
                        }
                        Buttons(state: context.state.state)
                    }
                }
            } compactLeading: {
                Image("Mark").resizable().scaledToFit().frame(width: 24, height: 24).clipShape(Circle())
            } compactTrailing: {
                StateDot(state: context.state.state)
            } minimal: {
                Image("Mark").resizable().scaledToFit().frame(width: 22, height: 22).clipShape(Circle())
            }
            .keylineTint(Palette.signal)
        }
    }
}

enum Palette {
    static let ground = Color(red: 0x12 / 255, green: 0x11 / 255, blue: 0x0E / 255)
    static let night = Color(red: 0x0A / 255, green: 0x09 / 255, blue: 0x07 / 255)  // the stand
    static let band = Color(red: 0xB8 / 255, green: 0x30 / 255, blue: 0x1F / 255)
    static let ink = Color(red: 0xF0 / 255, green: 0xEC / 255, blue: 0xE3 / 255)
    static let muted = Color(red: 0xA8 / 255, green: 0xA3 / 255, blue: 0x96 / 255)
    static let signal = Color(red: 0xE8 / 255, green: 0x45 / 255, blue: 0x3A / 255)
    static let amber = Color(red: 0xF5 / 255, green: 0xB4 / 255, blue: 0x3C / 255)
    static let orange = Color(red: 0xF0 / 255, green: 0x7A / 255, blue: 0x2B / 255)
}

/// The music on THURSDAY's card: the song, play/pause and next (the Mac's player, through the app).
struct MusicRow: View {
    let song: String
    let playing: Bool
    var art = ""
    @Environment(\.isLuminanceReduced) private var dimmed

    private var cover: UIImage? {
        art.isEmpty ? nil : WidgetLink.artFile(art).flatMap { UIImage(contentsOfFile: $0.path) }
    }

    var body: some View {
        HStack(spacing: 10) {
            if let cover {
                Image(uiImage: cover).resizable().scaledToFill().frame(width: 34, height: 34)
                    .clipShape(RoundedRectangle(cornerRadius: 7, style: .continuous))
                    .opacity(dimmed ? 0.55 : 1)
                    .accessibilityHidden(true)
            } else {
                Image(systemName: "music.note").font(.system(size: 11, weight: .semibold)).foregroundStyle(Palette.muted)
            }
            Text(song).font(.system(size: 13, weight: .medium)).foregroundStyle(Palette.ink).lineLimit(1)
            Spacer(minLength: 4)
            Button(intent: MusicToggleIntent()) {
                Image(systemName: playing ? "pause.fill" : "play.fill").font(.system(size: 13, weight: .bold))
                    .foregroundStyle(Palette.ground).frame(width: 30, height: 30).background(Circle().fill(Palette.ink))
            }
            .buttonStyle(.plain)
            Button(intent: MusicNextIntent()) {
                Image(systemName: "forward.fill").font(.system(size: 12, weight: .bold))
                    .foregroundStyle(Palette.ink).frame(width: 30, height: 30).background(Circle().fill(Palette.ink.opacity(0.12)))
            }
            .buttonStyle(.plain)
        }
    }
}

/// A small rounded chip, as under the web stand's clock; "hot" when a timer is done.
struct Chip<Content: View>: View {
    let icon: String
    var hot = false
    @ViewBuilder let content: Content
    var body: some View {
        HStack(spacing: 5) {
            Image(systemName: icon).font(.system(size: 10, weight: .semibold))
            content
        }
        .font(.system(size: 12, weight: .semibold))
        .foregroundStyle(hot ? Palette.ground : Palette.ink)
        .padding(.horizontal, 9)
        .padding(.vertical, 5)
        .background(Capsule().fill(hot ? Palette.orange : Palette.ink.opacity(0.1)))
    }
}

private func words(_ state: String) -> String {
    switch state {
    case "listening": return "Listening"
    case "thinking": return "Thinking"
    case "speaking": return "Speaking"
    case "wake": return "Say “Hey THURSDAY”"
    default: return "Here"
    }
}

struct LockView: View {
    let content: ThursdayActivity.ContentState
    @Environment(\.isLuminanceReduced) private var dimmed  // the always-on display: quieter
    @Environment(\.isActivityFullscreen) private var full  // StandBy, once tapped open

    var body: some View {
        if content.stand && content.state == "wake" { standClock } else { card }
    }

    /// The stand waiting for "Hey THURSDAY" (HorizonCard): the clock, and her moons on what matters soonest: running
    /// timers (iOS counts them down itself), her thought, the next alarm, today's next event.
    private var standClock: some View {
        HorizonCard(moons: moons, hasMusic: !content.song.isEmpty, full: full, dimmed: dimmed) {
            MusicRow(song: content.song, playing: content.playing, art: content.art)
        }
    }

    private var moons: [HorizonCard<MusicRow>.Moon] {
        var all: [HorizonCard<MusicRow>.Moon] = content.timers.map { t in
            let over = t.done || t.ends <= .now
            return .init(name: t.label.isEmpty ? "Timer" : t.label, mark: over ? .text("Done") : .countdown(t.ends), color: over ? Palette.orange : nil)
        }
        if content.thought { all.append(.init(name: "She has", mark: .text("a thought"), color: Palette.amber)) }
        if !content.alarm.isEmpty { all.append(.init(name: "Alarm", mark: .text(content.alarm))) }
        if !content.event.isEmpty { all.append(.init(name: content.event, mark: .text(content.eventTime))) }
        return all
    }

    private var card: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 12) {
                Image("Mark").resizable().scaledToFit().frame(width: 46, height: 46)
                    .clipShape(RoundedRectangle(cornerRadius: 11, style: .continuous))
                VStack(alignment: .leading, spacing: 2) {
                    Text("THURSDAY").font(.system(size: 12, weight: .semibold)).kerning(2.6).foregroundStyle(Palette.ink)
                    StateLabel(state: content.state)
                }
                Spacer()
                StateDot(state: content.state)
            }
            if !content.line.isEmpty {
                Text(content.line)
                    .font(.system(size: 18, weight: .medium))
                    .foregroundStyle(Palette.ink)
                    .lineLimit(3)
            }
            if !content.song.isEmpty { MusicRow(song: content.song, playing: content.playing, art: content.art) }
            Buttons(state: content.state)
        }
        .padding(16)
    }
}

struct StateLabel: View {
    let state: String
    var body: some View {
        Text(words(state))
            .font(.system(size: 13, weight: .medium))
            .foregroundStyle(state == "speaking" ? Palette.signal : Palette.muted)
    }
}

/// The five stripe colours as a small level, lit while she speaks.
struct StateDot: View {
    let state: String
    private let colors: [Color] = [.init(red: 0.18, green: 0.42, blue: 0.84), .init(red: 0.31, green: 0.64, blue: 0.42),
                                   .init(red: 0.91, green: 0.65, blue: 0.16), .init(red: 0.94, green: 0.48, blue: 0.17), Palette.signal]
    var body: some View {
        HStack(alignment: .bottom, spacing: 2) {
            ForEach(0..<5, id: \.self) { i in
                Capsule().fill(colors[i].opacity(state == "speaking" ? 1 : 0.4))
                    .frame(width: 3, height: state == "speaking" ? [9, 15, 7, 12, 8][i] : 5)
            }
        }
        .frame(height: 16)
    }
}

struct Buttons: View {
    let state: String
    var body: some View {
        HStack(spacing: 14) {
            Spacer()
            if state == "speaking" || state == "thinking" {
                Button(intent: StopIntent()) {
                    Image(systemName: "xmark").font(.system(size: 17, weight: .bold)).foregroundStyle(.white)
                        .frame(width: 48, height: 48).background(Circle().fill(Palette.signal))
                }
                .buttonStyle(.plain)
            } else {
                Button(intent: ReplyIntent()) {
                    Image(systemName: "mic.fill").font(.system(size: 18, weight: .semibold)).foregroundStyle(Palette.ground)
                        .frame(width: 48, height: 48).background(Circle().fill(Palette.ink))
                }
                .buttonStyle(.plain)
            }
            Spacer()
        }
    }
}
