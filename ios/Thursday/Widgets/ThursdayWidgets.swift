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
        if #available(iOS 26.0, *) { BackupAlarmActivity() }
    }
}

/// Voice mode on the lock screen, in StandBy and in the Dynamic Island, in the web app's look: the planet, her state,
/// the line that matters now, and Reply (the cream mic) and Stop (the red X).
struct VoiceLiveActivity: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: ThursdayActivity.self) { context in
            LockView(content: context.state)
                .activityBackgroundTint(Palette.ground)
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
    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: "music.note").font(.system(size: 11, weight: .semibold)).foregroundStyle(Palette.muted)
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

    var body: some View {
        if content.stand && content.state == "wake" { standClock } else { card }
    }

    /// The stand waiting for "Hey THURSDAY", as on the web stand: her planet, the clock, and around it the next alarm,
    /// running timers (iOS counts them down itself), the music and her thought. StandBy shows it full screen.
    private var standClock: some View {
        HStack(spacing: 16) {
            Image("Planet").resizable().scaledToFit().frame(width: 118)
                .opacity(dimmed ? 0.55 : 1)
            VStack(alignment: .leading, spacing: 6) {
                Text(Date.now, style: .time)
                    .font(.system(size: 42, weight: .light))
                    .monospacedDigit()
                    .foregroundStyle(dimmed ? Palette.muted : Palette.ink)
                Text(content.thought ? "She has a thought · say “Hey THURSDAY”" : "Say “Hey THURSDAY”")
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(content.thought ? Palette.amber : Palette.muted)
                HStack(spacing: 6) {
                    if !content.alarm.isEmpty { Chip(icon: "bell.fill") { Text("Alarm \(content.alarm)") } }
                    ForEach(content.timers, id: \.self) { t in
                        Chip(icon: "timer", hot: t.done || t.ends <= .now) {
                            if t.done || t.ends <= .now {
                                Text("\(t.label.isEmpty ? "Timer" : t.label) done")
                            } else {
                                HStack(spacing: 4) {
                                    Text(timerInterval: Date.now...t.ends, countsDown: true).monospacedDigit()
                                    if !t.label.isEmpty { Text(t.label).foregroundStyle(Palette.muted) }
                                }
                            }
                        }
                    }
                }
                if !content.song.isEmpty { MusicRow(song: content.song, playing: content.playing) }
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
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
            if !content.song.isEmpty { MusicRow(song: content.song, playing: content.playing) }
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
