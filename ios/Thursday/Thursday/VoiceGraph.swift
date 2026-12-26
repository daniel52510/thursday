@preconcurrency import AVFoundation
import Foundation

/// One audio engine with her voice, the music and the mic wired in (2026-12-24). iOS can say an engine started while no
/// sound moves yet; playing then froze the app or crashed it. So a graph only counts as up once it has rendered sound,
/// and one that doesn't come up is thrown away for a fresh one. The calls here can block: VoiceAudio makes them on its
/// own queue, never the main thread.
final class VoiceGraph: @unchecked Sendable {
    enum Failure: Error { case silent, play(String) }

    let engine = AVAudioEngine()
    let voice = AVAudioPlayerNode()
    let music = AVAudioPlayerNode()
    private let onMic: (AVAudioPCMBuffer) -> Void
    private let onOut: (AVAudioPCMBuffer) -> Void
    private let rendered = Counter(), heard = Counter()
    /// Which try this is (1 to 3), and whether iOS's echo cancellation is on: off while it only waits, on Bluetooth,
    /// or when nothing else worked.
    let attempt: Int, echoCancel: Bool

    init(attempt: Int, echoCancel: Bool, onMic: @escaping (AVAudioPCMBuffer) -> Void, onOut: @escaping (AVAudioPCMBuffer) -> Void) {
        self.attempt = attempt
        self.echoCancel = echoCancel
        self.onMic = onMic
        self.onOut = onOut
    }

    func start(format: AVAudioFormat) throws {
        if echoCancel {
            try engine.inputNode.setVoiceProcessingEnabled(true)  // her voice stays out of the mic
            // Voice processing turns other audio far down by default: only a little here, and steady. Advanced ducking
            // dipped it whenever iOS thought it heard a voice, the song's own singer included (2026-12-24).
            engine.inputNode.voiceProcessingOtherAudioDuckingConfiguration =
                .init(enableAdvancedDucking: false, duckingLevel: .min)
        }
        engine.attach(voice)
        engine.attach(music)
        engine.connect(voice, to: engine.mainMixerNode, format: format)
        engine.connect(music, to: engine.mainMixerNode, format: format)
        installMicTap()
        engine.mainMixerNode.installTap(onBus: 0, bufferSize: 1024, format: nil) { [rendered, onOut] buffer, _ in
            rendered.add()
            onOut(buffer)
        }
        try run()
    }

    /// After a route change (AirPods in or out) or a call, the engine has stopped: the same one again, with the mic's
    /// new format.
    func resume() throws {
        try AVAudioSession.sharedInstance().setActive(true)
        if !engine.isRunning {
            engine.inputNode.removeTap(onBus: 0)
            installMicTap()
        }
        try run()
    }

    /// Also when it never came up: taps off, players and engine stopped.
    func tearDown() {
        voice.stop()  // what was queued counts as played, so a reply cut here still ends for the server
        music.stop()
        engine.inputNode.removeTap(onBus: 0)
        engine.mainMixerNode.removeTap(onBus: 0)
        engine.stop()
        if echoCancel { try? engine.inputNode.setVoiceProcessingEnabled(false) }  // iOS's call volume goes with it, now
    }

    /// For the log: whether the engine says it runs, and what has really moved in and out.
    var report: String {
        let mic = engine.inputNode.outputFormat(forBus: 0), out = engine.outputNode.outputFormat(forBus: 0)
        return "echo \(echoCancel ? "on" : "off"), running \(engine.isRunning), out \(rendered.value) buffers, "
            + "mic \(heard.value) buffers, mic \(Int(mic.sampleRate)) Hz x\(mic.channelCount), "
            + "out \(Int(out.sampleRate)) Hz x\(out.channelCount)"
    }

    /// Her player, if the engine is running; whether it plays.
    func play(_ player: AVAudioPlayerNode) -> Bool { engine.isRunning && THPlay(player) == nil }

    private func run() throws {
        if !engine.isRunning {
            engine.prepare()
            try engine.start()
        }
        // Sound has to really move before anything plays: usually there within a few ms. The start itself can change
        // the route (Bluetooth going to its headset mode), and iOS then stops the engine: the same one again.
        let before = rendered.value, deadline = Date().addingTimeInterval(1.2)
        var restarts = 0
        while rendered.value == before {
            guard Date() < deadline else { throw Failure.silent }
            if !engine.isRunning {
                guard restarts < 3 else { throw Failure.silent }
                restarts += 1
                Thread.sleep(forTimeInterval: 0.05)
                engine.inputNode.removeTap(onBus: 0)
                installMicTap()
                engine.prepare()
                try engine.start()
            }
            Thread.sleep(forTimeInterval: 0.005)
        }
        for player in [voice, music] {
            if let reason = THPlay(player) { throw Failure.play(reason) }
        }
    }

    private(set) var micMissing = false

    /// A route with no usable mic (a Bluetooth speaker or car that only plays): no tap until there is one. Tapping a
    /// 0-channel input is a crash (2026-12-24, away from home).
    private func installMicTap() {
        let hardware = engine.inputNode.inputFormat(forBus: 0)
        micMissing = hardware.sampleRate <= 0 || hardware.channelCount == 0
        guard !micMissing else { return }
        engine.inputNode.installTap(onBus: 0, bufferSize: 1024, format: nil) { [heard, onMic] buffer, _ in
            heard.add()
            onMic(buffer)
        }
    }
}

/// A count shared between the audio threads, VoiceAudio's queue and the main thread.
final class Counter: @unchecked Sendable {
    private let lock = NSLock()
    private var count = 0
    var value: Int { lock.withLock { count } }
    @discardableResult func add() -> Int { lock.withLock { count += 1; return count } }
}
