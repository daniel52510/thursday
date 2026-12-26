import AVFoundation
import CallKit
import UIKit

/// When something else takes the phone's audio (a call, Siri, another app), and getting it back (2026-12-25).
/// iOS says when it's taken but often never says it's free again: his music stayed silent until he tapped This iPhone,
/// the volume read a stale 65% (iOS only reports it to an app that has the audio), and a stand would have gone deaf.
/// So while THURSDAY is in front it's asked for again every 2 s, but never during a call or over another app's sound.
@MainActor
final class AudioHold {
    static let shared = AudioHold()
    private(set) var held = false
    private var onChange: [String: (Bool) -> Void] = [:]
    private var probe: Task<Void, Never>?
    private let calls = CXCallObserver()

    private init() {
        let center = NotificationCenter.default
        center.addObserver(forName: AVAudioSession.interruptionNotification, object: nil, queue: .main) { [weak self] note in
            let raw = note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt
            let reason = note.userInfo?[AVAudioSessionInterruptionReasonKey] as? UInt
            MainActor.assumeIsolated {
                if raw == AVAudioSession.InterruptionType.began.rawValue { self?.began(reason) } else { self?.free("iOS says it's free") }
            }
        }
        center.addObserver(forName: UIApplication.didBecomeActiveNotification, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { if self?.held == true { self?.ask() } }
        }
    }

    /// `who` hears true when the audio is taken and false when it's back.
    func listen(_ who: String, _ change: @escaping (Bool) -> Void) { onChange[who] = change }
    func unlisten(_ who: String) { onChange[who] = nil }

    private var inCall: Bool { calls.calls.contains { !$0.hasEnded } }

    private func began(_ reason: UInt?) {
        VoiceLog.write("hold: audio taken, reason \(reason.map(String.init) ?? "none"), call \(inCall), "
            + "other audio \(AVAudioSession.sharedInstance().isOtherAudioPlaying), app in front \(UIApplication.shared.applicationState == .active)")
        held = true
        onChange.values.forEach { $0(true) }
        ask(after: 1)
    }

    private func ask(after wait: Double = 0) {
        probe?.cancel()
        probe = Task { [weak self] in
            try? await Task.sleep(for: .seconds(wait))
            while !Task.isCancelled, let self, self.held {
                if UIApplication.shared.applicationState == .active, !self.inCall, !AVAudioSession.sharedInstance().isOtherAudioPlaying {
                    let got = await Task.detached { (try? AVAudioSession.sharedInstance().setActive(true)) != nil }.value  // it can block
                    if Task.isCancelled { return }
                    if got { self.free("taken back") ; return }
                }
                try? await Task.sleep(for: .seconds(2))
            }
        }
    }

    /// He asked for it himself (the card's button, a Shortcut), so also with the app behind; not during a call.
    func tryNow() async {
        guard held, !inCall else { return }
        if await Task.detached(operation: { (try? AVAudioSession.sharedInstance().setActive(true)) != nil }).value { free("asked for it") }
    }

    private func free(_ how: String) {
        probe?.cancel(); probe = nil
        guard held else { return }
        held = false
        VoiceLog.write("hold: audio back (\(how))")
        onChange.values.forEach { $0(false) }
    }
}
