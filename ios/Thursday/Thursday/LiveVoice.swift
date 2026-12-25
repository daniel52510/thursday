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
    func stand(alarm: String? = nil, event: String? = nil, eventTime: String? = nil, timers: [ThursdayActivity.Countdown]? = nil, song: String? = nil, playing: Bool? = nil,
               art: String? = nil, thought: Bool? = nil) {
        var next = content
        if let playing { next.playing = playing }
        if let alarm { next.alarm = alarm }
        if let event { next.event = String(event.prefix(40)) }
        if let eventTime { next.eventTime = eventTime }
        if let timers { next.timers = Array(timers.prefix(2)) }
        if let song { next.song = String(song.prefix(60)) }
        if let art { next.art = art }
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
