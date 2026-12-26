import Foundation
import ThursdayKit
import UIKit

/// Listens for "Hey THURSDAY" on the phone (2026-12-25): the mic frames that would otherwise go nowhere come here, not to
/// the Mac. After a wake it keeps what he says until the Mac listens, so "Hey THURSDAY, what's the weather" in one
/// breath arrives whole.
final class WakeEar: @unchecked Sendable {
    /// Two scores of 0.4 in a row, as on the Mac (STAND_WAKE_*).
    private static let near: Float = 0.15
    private static let keep = 16_000 * 10  // at most this much of what he says while the Mac isn't there yet

    private let queue = DispatchQueue(label: "thursday.wake", qos: .userInitiated)
    // On the queue.
    private var word: WakeWord?
    private var gate = WakeGate()
    private var on = false
    private var held: [Int16]?
    private var stats = Stats()
    private var nearAt = Date.distantPast

    /// Heard it, and how sure; on the main thread.
    var onWake: (@MainActor (Float) -> Void)?

    /// What it did since the last report (WakeLog).
    struct Stats { var steps = 0, seconds = 0.0, slowest = 0.0, near = 0, best: Float = 0, peak = -120.0, gain = 1.0 }

    /// Loads the models the first time; whether it can listen.
    func load() async -> Bool {
        await withCheckedContinuation { done in
            queue.async {
                if self.word == nil {
                    do {
                        let began = Date()
                        self.word = WakeWord(try WakeModels { Bundle.main.path(forResource: $0, ofType: "onnx") })
                        VoiceLog.write("wake: models \(self.word == nil ? "don't run" : "ready in \(Int(-began.timeIntervalSinceNow * 1000)) ms")")
                    } catch { VoiceLog.write("wake: \(error)") }
                }
                done.resume(returning: self.word != nil)
            }
        }
    }

    /// Whether frames are listened to. Turning on starts afresh: what it heard before a conversation isn't part of this.
    func listen(_ want: Bool) {
        queue.async {
            guard want != self.on else { return }
            self.on = want
            if want { self.word?.reset(); self.gate.reset() }
        }
    }

    /// One mic frame, from the audio thread.
    func hear(_ frame: Data) {
        queue.async {
            let samples = frame.withUnsafeBytes { Array($0.bindMemory(to: Int16.self)) }
            if self.held != nil {
                if self.held!.count < Self.keep { self.held! += samples }
                return
            }
            guard self.on, let word = self.word else { return }
            let began = DispatchTime.now()
            let scores = word.feed(samples)
            guard !scores.isEmpty else { return }
            let took = Double(DispatchTime.now().uptimeNanoseconds - began.uptimeNanoseconds) / 1e9
            self.stats.steps += scores.count
            self.stats.seconds += took
            self.stats.slowest = max(self.stats.slowest, took)
            self.stats.peak = max(self.stats.peak, word.peak)
            self.stats.gain = word.gain
            for score in scores {
                self.stats.best = max(self.stats.best, score)
                if score >= Self.near, score < self.gate.threshold, -self.nearAt.timeIntervalSinceNow > 2 {
                    self.nearAt = Date()
                    self.stats.near += 1
                }
                guard self.gate.feed(score) else { continue }
                self.held = []  // from here on it's his question
                word.reset()
                DispatchQueue.main.async { MainActor.assumeIsolated { self.onWake?(score) } }
                return
            }
        }
    }

    /// Keep what he says from now on: he pressed Talk, and the Mac isn't there yet.
    func hold() { queue.async { if self.held == nil { self.held = [] } } }

    /// What he said since the wake, once: the Mac is listening now (or it's too late, and it's forgotten).
    func release() -> Data {
        queue.sync {
            defer { held = nil }
            return (held ?? []).withUnsafeBufferPointer { Data(buffer: $0) }
        }
    }

    func takeStats() -> Stats { queue.sync { defer { stats = Stats() }; return stats } }
}

/// How listening is going, in the app's log every 10 minutes and at each wake: scripts/wake_report.py turns it into
/// battery per hour and wakes per hour. Numbers only, never sound or words.
@MainActor
final class WakeLog {
    private var timer: Task<Void, Never>?
    private let ear: WakeEar
    init(_ ear: WakeEar) { self.ear = ear }

    func start() {
        guard timer == nil else { return }
        UIDevice.current.isBatteryMonitoringEnabled = true
        write("start")
        timer = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(600))
                guard !Task.isCancelled else { return }
                self?.write("on")
            }
        }
    }

    func stop(_ why: String) {
        guard timer != nil else { return }
        timer?.cancel(); timer = nil
        write("stop (\(why))")
    }

    private func write(_ what: String) {
        let s = ear.takeStats(), d = UIDevice.current
        let power = d.batteryState == .unplugged ? "unplugged" : "charging"
        VoiceLog.write("wake: \(what), battery \(Int((d.batteryLevel * 100).rounded()))% \(power), heard \(s.steps * 80 / 1000) s, "
            + String(format: "%.1f ms a step, slowest %.0f, near %d, best %.2f, peak %.0f dBFS x%.1f",
                     s.steps > 0 ? s.seconds / Double(s.steps) * 1000 : 0, s.slowest * 1000, s.near, s.best, s.peak, s.gain))
    }
}
