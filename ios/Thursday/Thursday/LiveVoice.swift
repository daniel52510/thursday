import ActivityKit
import Foundation

/// The Live Activity for voice mode (ThursdayActivity): started when voice mode opens (the app is in front then, as
/// iOS requires), updated from native voice's events, also with the screen locked, and ended when it closes. iOS
/// ends any Live Activity after 8 hours; reopening voice mode starts a new one.
@MainActor
final class LiveVoice {
    private var activity: Activity<ThursdayActivity>?
    private var content = ThursdayActivity.ContentState(state: "idle", line: "", stand: false)

    var running: Bool { activity != nil }

    func start(stand: Bool) {
        content.stand = stand
        guard activity == nil, ActivityAuthorizationInfo().areActivitiesEnabled else { return }
        for old in Activity<ThursdayActivity>.activities {  // one from before a crash or a reinstall
            Task { await old.end(nil, dismissalPolicy: .immediate) }
        }
        activity = try? Activity.request(attributes: ThursdayActivity(), content: .init(state: content, staleDate: nil))
    }

    func update(state: String? = nil, line: String? = nil, stand: Bool? = nil) {
        var next = content
        if let state { next.state = state }
        if let line { next.line = String(line.prefix(160)) }
        if let stand { next.stand = stand }
        if state == "listening" && line == nil { next.line = "" }
        if state == "wake" { next.line = "" }
        guard next != content else { return }
        content = next
        guard let activity else { return }
        Task { await activity.update(.init(state: next, staleDate: nil)) }
    }

    /// The stand's chips: alarm, timers, music, her thought.
    func stand(alarm: String? = nil, timers: [ThursdayActivity.Countdown]? = nil, song: String? = nil, playing: Bool? = nil,
               thought: Bool? = nil) {
        var next = content
        if let playing { next.playing = playing }
        if let alarm { next.alarm = alarm }
        if let timers { next.timers = Array(timers.prefix(2)) }
        if let song { next.song = String(song.prefix(60)) }
        if let thought { next.thought = thought }
        guard next != content else { return }
        content = next
        guard let activity else { return }
        Task { await activity.update(.init(state: next, staleDate: nil)) }
    }

    func end() {
        guard let activity else { return }
        self.activity = nil
        Task { await activity.end(nil, dismissalPolicy: .immediate) }
    }
}
