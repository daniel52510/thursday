import ActivityKit
import Foundation
import UIKit

/// The Live Activity for voice mode (ThursdayActivity): started when voice mode opens (the app is in front then, as
/// iOS requires), updated from native voice's events, also with the screen locked, and ended when it closes. iOS
/// ends any Live Activity after 8 hours; the app starts a new one the next time it's in front (`renew`).
@MainActor
final class LiveVoice {
    private var activity: Activity<ThursdayActivity>?
    private var content = ThursdayActivity.ContentState(state: "idle", line: "", stand: false)

    var running: Bool { activity != nil }

    init() {
        NotificationCenter.default.addObserver(forName: UIApplication.didBecomeActiveNotification, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.renew() }
        }
    }

    /// iOS ended the card (8 hours, or he swiped it away) while voice mode is still on: a new one, with what it showed.
    private func renew() {
        guard let old = activity, old.activityState == .ended || old.activityState == .dismissed else { return }
        activity = nil
        start(stand: content.stand)
    }

    func start(stand: Bool) {
        content.stand = stand
        guard activity == nil, ActivityAuthorizationInfo().areActivitiesEnabled else { return }
        for old in Activity<ThursdayActivity>.activities {  // one from before a crash or a reinstall
            Task { await old.end(nil, dismissalPolicy: .immediate) }
        }
        activity = try? Activity.request(attributes: ThursdayActivity(), content: .init(state: content, staleDate: stale))
        if activity == nil { VoiceLog.write("card: iOS didn't show one") }
    }

    /// A card the app hasn't spoken to for this long says it stopped (iOS closed the app, the phone restarted).
    private var stale: Date { sent = .now; return .now + 15 * 60 }
    private var sent = Date.distantPast

    /// Nothing new, only that the app is still here.
    func touch() {
        guard let activity, -sent.timeIntervalSinceNow > 240 else { return }
        let now = content, until = stale
        Task { await activity.update(.init(state: now, staleDate: until)) }
    }

    func update(state: String? = nil, line: String? = nil, stand: Bool? = nil) {
        var next = content
        if let state { next.state = state }
        if let line { next.line = String(line.prefix(160)) }
        if let stand { next.stand = stand }
        if state == "listening" && line == nil { next.line = "" }
        if let state, ["wake", "waiting", "paused", "offline"].contains(state) { next.line = "" }
        if next.state != content.state { next.levels = [] }
        guard next != content else { return }
        next.turn = (next.turn + 1) % 5
        content = next
        guard let activity else { return }
        let until = stale
        Task { await activity.update(.init(state: next, staleDate: until)) }
    }

    var state: String { content.state }
    private var waving = false
    private(set) var waves = 0, slowestWave = 0.0  // for the log: whether iOS keeps up

    /// The bars, about twice a second while someone talks. One at a time: if iOS is slow, the next is skipped, so her state
    /// and the Stop button never queue behind them.
    func wave(_ levels: [Int]) {
        guard let activity, !waving, levels != content.levels else { return }
        content.levels = levels
        waving = true
        let now = content, until = stale, began = Date()
        Task {
            await activity.update(.init(state: now, staleDate: until))
            waving = false
            waves += 1
            slowestWave = max(slowestWave, -began.timeIntervalSinceNow)
        }
    }

    func wavesDone() -> (count: Int, slowest: Double) {
        defer { waves = 0; slowestWave = 0 }
        return (waves, slowestWave)
    }

    /// The stand's chips: alarm, timers, music, her thought.
    func stand(alarm: String? = nil, event: String? = nil, eventTime: String? = nil, timers: [ThursdayActivity.Countdown]? = nil, song: String? = nil, playing: Bool? = nil,
               art: String? = nil, thought: Bool? = nil, dj: Bool? = nil, next upcoming: String? = nil, mixing: Bool? = nil) {
        var next = content
        if let playing { next.playing = playing }
        if let alarm { next.alarm = alarm }
        if let event { next.event = String(event.prefix(40)) }
        if let eventTime { next.eventTime = eventTime }
        if let timers { next.timers = Array(timers.prefix(2)) }
        if let song { next.song = String(song.prefix(120)) }
        if let art { next.art = art }
        if let thought { next.thought = thought }
        if let dj { next.dj = dj }
        if let upcoming { next.next = String(upcoming.prefix(80)) }
        if let mixing { next.mixing = mixing }
        guard next != content else { return }
        content = next
        guard let activity else { return }
        let until = stale
        Task { await activity.update(.init(state: next, staleDate: until)) }
    }

    func end() {
        guard let activity else { return }
        self.activity = nil
        Task { await activity.end(nil, dismissalPolicy: .immediate) }
    }
}
