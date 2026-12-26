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
/// the line that matters now, the music, and one button at most: Stop while she thinks or speaks, the mic while she's
/// idle. None while she listens: she already is, and a mic there did nothing.
struct VoiceLiveActivity: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: ThursdayActivity.self) { context in
            LockView(content: context.state.now(stale: context.isStale))
                .activityBackgroundTint(context.state.stand && context.state.state == "wake" ? Palette.night : Palette.ground)
                .activitySystemActionForegroundColor(Palette.ink)
        } dynamicIsland: { context in
            let state = context.state.now(stale: context.isStale).state
            return DynamicIsland {
                DynamicIslandExpandedRegion(.leading) {
                    HStack(spacing: 8) {
                        TinyOrbit(state: state, turn: context.state.turn, size: 32)
                        Text(words(state, short: true)).font(.system(size: 14, weight: .medium)).foregroundStyle(Palette.muted)
                    }
                    .padding(.leading, 4)
                }
                DynamicIslandExpandedRegion(.trailing) {
                    StateDot(state: state, levels: context.state.levels).padding(.trailing, 6).padding(.top, 8)
                }
                DynamicIslandExpandedRegion(.bottom) {
                    VStack(spacing: 10) {
                        if !context.state.line.isEmpty || VoiceButton.shows(state) || state == "offline" {
                            HStack(spacing: 12) {
                                Text(context.state.line.isEmpty ? words(state) : context.state.line)
                                    .font(Look.serif(19)).foregroundStyle(Palette.ink).lineLimit(3)
                                Spacer(minLength: 0)
                                VoiceButton(state: state)
                            }
                        }
                        if context.state.line.isEmpty && !context.state.song.isEmpty {
                            MusicRow(context.state)
                        }
                    }
                    .padding(.horizontal, 4)
                }
            } compactLeading: {
                TinyOrbit(state: state, turn: context.state.turn, size: 25)
            } compactTrailing: {
                StateDot(state: state, levels: context.state.levels)
            } minimal: {
                TinyOrbit(state: state, turn: context.state.turn, size: 23)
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

/// The music on THURSDAY's card: the song, play/pause and next (the Mac's player, through the app). During a DJ set the
/// second line is what's next, and the set can be ended instead of paused. Two lines either way: iOS cuts a card at 160 points.
struct MusicRow: View {
    let content: ThursdayActivity.ContentState
    init(_ content: ThursdayActivity.ContentState) { self.content = content }
    @Environment(\.isLuminanceReduced) private var dimmed

    private var cover: UIImage? {
        content.art.isEmpty ? nil : WidgetLink.artFile(content.art).flatMap { UIImage(contentsOfFile: $0.path) }
    }

    /// "Next: Slow Motion Rain", or nothing when it isn't a set or she hasn't chosen yet.
    private var upNext: String {
        guard content.dj else { return "" }
        let next = Look.title(content.next)
        if content.mixing { return next.isEmpty ? "Mixing…" : "Mixing into \(next)" }
        return next.isEmpty ? "" : "Next: \(next)"
    }

    var body: some View {
        let song = Look.song(content.song), ink = dimmed ? Palette.muted : Palette.ink
        HStack(spacing: 11) {
            Group {
                if let cover {
                    Image(uiImage: cover).resizable().scaledToFill().opacity(dimmed ? 0.55 : 1)
                } else {
                    Palette.ink.opacity(0.08).overlay {
                        Image(systemName: "music.note").font(.system(size: 14, weight: .medium)).foregroundStyle(Palette.muted)
                    }
                }
            }
            .frame(width: 38, height: 38)
            .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
            .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 1) {
                if upNext.isEmpty || song.artist.isEmpty {
                    Text(song.title).font(.system(size: 14, weight: .semibold)).foregroundStyle(ink)
                } else {
                    Text("\(Text(song.title).font(.system(size: 14, weight: .semibold)).foregroundStyle(ink))\(Text(" · " + song.artist).font(.system(size: 12.5)).foregroundStyle(Palette.muted))")
                }
                if !upNext.isEmpty {
                    Text(upNext).font(.system(size: 12.5)).foregroundStyle(content.mixing ? ink : Palette.muted)
                } else if !song.artist.isEmpty {
                    Text(song.artist).font(.system(size: 12.5)).foregroundStyle(Palette.muted)
                }
            }
            .lineLimit(1)
            .contentTransition(.opacity)
            Spacer(minLength: 4)
            if content.dj {
                RoundButton(intent: EndSetIntent(), icon: "stop.fill", label: "End set", main: false)
                RoundButton(intent: MusicNextIntent(), icon: "forward.fill", label: "Skip song", main: false)
                    .disabled(content.mixing).opacity(content.mixing ? 0.4 : 1)
            } else {
                RoundButton(intent: MusicToggleIntent(), icon: content.playing ? "pause.fill" : "play.fill", label: content.playing ? "Pause" : "Play", main: false)
                RoundButton(intent: MusicNextIntent(), icon: "forward.fill", label: "Next song", main: false)
            }
        }
    }
}

private func words(_ state: String, short: Bool = false) -> String {
    switch state {
    case "listening": return "Listening"
    case "thinking": return "Thinking"
    case "speaking": return "Speaking"
    case "wake": return short ? "Waiting" : "Say “Hey THURSDAY”"
    case "waiting": return short ? "Waiting" : "Listening for “Hey THURSDAY”"
    case "paused": return short ? "Not listening" : "Not listening right now"
    case "offline": return "Disconnected"
    default: return short ? "THURSDAY" : "Here when you need me"
    }
}

private extension ThursdayActivity.ContentState {
    /// A card the app stopped talking to (iOS closed it, the phone restarted) doesn't go on saying it listens.
    func now(stale: Bool) -> Self {
        guard stale else { return self }
        var old = self
        old.state = "paused"; old.line = ""; old.song = ""; old.dj = false
        return old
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
            MusicRow(content)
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

    /// Her state in the stand's serif; once there are words, they take its place and the state goes small above them. iOS
    /// cuts a card off at 160 points: with music under it the words get two lines, without it four.
    private var card: some View {
        let waiting = content.state == "waiting"  // "Listening for", and under it what to say
        let speaking = content.state == "speaking"  // Stop has the corner then, so the bars sit by her state
        let music = !content.song.isEmpty, quiet = content.line.isEmpty && !waiting, ink = dimmed ? Palette.muted : Palette.ink
        return VStack(spacing: 11) {
            HStack(alignment: quiet ? .center : .top, spacing: 12) {
                if quiet {
                    TinyOrbit(state: content.state, turn: content.turn, size: 44, ink: ink)
                    Text(words(content.state)).font(Look.serif(23)).foregroundStyle(ink).lineLimit(1).minimumScaleFactor(0.8)
                        .contentTransition(.opacity)
                    if speaking { StateDot(state: content.state, levels: content.levels) }
                } else {
                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 6) {
                            TinyOrbit(state: content.state, turn: content.turn, size: 22, ink: ink)
                            Text(waiting ? "Listening for" : words(content.state, short: true)).font(Look.small).foregroundStyle(Palette.muted)
                            if speaking { StateDot(state: content.state, levels: content.levels) }
                        }
                        Text(waiting ? "“Hey THURSDAY”" : content.line).font(Look.serif(waiting ? 23 : 19)).foregroundStyle(ink).lineLimit(music ? 2 : 4)
                            .fixedSize(horizontal: false, vertical: true)
                            .contentTransition(.opacity)
                    }
                }
                Spacer(minLength: 0)
                if VoiceButton.shows(content.state) { VoiceButton(state: content.state) } else { StateDot(state: content.state, levels: content.levels).padding(.top, quiet ? 0 : 2) }
            }
            .frame(minHeight: 44)
            if music {
                Hairline()
                MusicRow(content)
            }
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 14)
    }
}

/// The five stripe colours: the sound of whoever talks, five dots otherwise. iOS glides from one set of heights to the next;
/// on the always-on display nothing moves, so there they keep one shape.
struct StateDot: View {
    let state: String
    var levels: [Int] = []
    @Environment(\.isLuminanceReduced) private var dimmed
    private let colors: [Color] = [.init(red: 0.18, green: 0.42, blue: 0.84), .init(red: 0.31, green: 0.64, blue: 0.42),
                                   .init(red: 0.91, green: 0.65, blue: 0.16), .init(red: 0.94, green: 0.48, blue: 0.17), Palette.signal]

    private func height(_ i: Int) -> CGFloat {
        guard state == "speaking" || state == "listening" else { return 4 }
        if levels.count == 5, !dimmed { return 4 + 1.2 * CGFloat(levels[i]) }
        return state == "speaking" ? [9, 15, 7, 12, 8][i] : 4
    }

    var body: some View {
        HStack(spacing: 3) {
            ForEach(0..<5, id: \.self) { i in
                Capsule().fill(colors[i].opacity(state == "speaking" || state == "listening" ? 1 : 0.45))
                    .frame(width: 4, height: height(i))
            }
        }
        .frame(height: 16)
        .animation(dimmed ? nil : .smooth(duration: 0.5), value: levels)
        .accessibilityHidden(true)
    }
}

/// The one thing to do right now.
struct VoiceButton: View {
    let state: String
    /// Not while she listens, nor without the Mac: a mic there would do nothing.
    static func shows(_ state: String) -> Bool { !["listening", "offline"].contains(state) }

    var body: some View {
        switch state {
        case "listening", "offline": EmptyView()
        case "paused": RoundButton(intent: StartListeningIntent(), icon: "mic.fill", label: "Listen again", size: 44)
        case "speaking", "thinking": RoundButton(intent: StopIntent(), icon: "stop.fill", label: "Stop", size: 44)
        default: RoundButton(intent: ReplyIntent(), icon: "mic.fill", label: "Talk", size: 44)
        }
    }
}
