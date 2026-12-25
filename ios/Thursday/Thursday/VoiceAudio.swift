@preconcurrency import AVFoundation
import Foundation
import ThursdayKit

/// Voice mode's sound, native: the mic through iOS's echo cancellation (voice processing, so talking over her works),
/// her voice and the Mac's music on their own players, and the cues. With the app's background audio mode it keeps
/// running with the screen locked. Mic frames come out of `onFrame` (16 kHz int16, ThursdayKit.MicFramer); her pieces
/// go in with playVoice, which reports when the reply starts and when it has fully played (for the server's
/// playback_started / playback_ended).
final class VoiceAudio: @unchecked Sendable {
    static let rate: Double = 24_000  // her TTS and the satellites' music both arrive at 24 kHz mono

    private let engine = AVAudioEngine()
    private let voice = AVAudioPlayerNode()
    private let music = AVAudioPlayerNode()
    private let format = AVAudioFormat(standardFormatWithSampleRate: VoiceAudio.rate, channels: 1)!
    private var framer: MicFramer?
    private var framerFormat: AVAudioFormat?
    private var framesOut = 0
    private var running = false

    /// From the audio thread: one 32 ms mic frame.
    var onFrame: (@Sendable (Data) -> Void)?
    var onFirstPlayed: (() -> Void)?
    var onDrained: (() -> Void)?

    // Main thread only.
    private var pending = 0, ended = false, started = false, generation = 0
    private var ping: AVAudioPlayer?, thinking: AVAudioPlayer?
    private var alarms: [String: AVAudioPCMBuffer] = [:]

    // Levels for the planet (0...1), written from the audio threads.
    private(set) var micLevel: Float = 0
    private(set) var outLevel: Float = 0

    func start() throws {
        guard !running else { return }
        // AirPods as a headset (their mic and their sound) while voice mode records; the speaker when nothing's in.
        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.playAndRecord, mode: .default,
                                options: [.defaultToSpeaker, .allowBluetoothHFP, .allowBluetoothA2DP])
        try session.setActive(true)
        try engine.inputNode.setVoiceProcessingEnabled(true)  // echo cancellation: her voice stays out of the mic
        // Voice processing turns other audio far down by default: only a little here, and steady. Advanced ducking
        // dipped it whenever iOS thought it heard a voice, the song's own singer included (2026-12-24). The music
        // that matters plays on `music` below, with her voice, and voice mode ducks that itself.
        engine.inputNode.voiceProcessingOtherAudioDuckingConfiguration =
            .init(enableAdvancedDucking: false, duckingLevel: .min)
        engine.attach(voice)
        engine.attach(music)
        engine.connect(voice, to: engine.mainMixerNode, format: format)
        engine.connect(music, to: engine.mainMixerNode, format: format)
        installMicTap()
        engine.mainMixerNode.installTap(onBus: 0, bufferSize: 1024, format: nil) { [weak self] buffer, _ in
            self?.outLevel = Self.level(buffer)
        }
        engine.prepare()
        try engine.start()
        voice.play()
        music.play()
        running = true
        // AirPods in or out, Bluetooth coming and going, a call or Siri ending: start again, safely (resume). Once per
        // session, removed in stop(). (2026-12-24: added on every open and never removed, and the interruption one
        // ran even with voice mode closed; with no usable mic engine.start() failed quietly, then play() on the
        // stopped engine crashed the app, seconds into voice mode while he travelled.)
        observers = [
            NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine, queue: .main) {
                [weak self] _ in self?.resume("route change")
            },
            NotificationCenter.default.addObserver(forName: AVAudioSession.interruptionNotification, object: nil, queue: .main) {
                [weak self] note in
                guard let raw = note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt,
                      AVAudioSession.InterruptionType(rawValue: raw) == .ended else { return }
                try? AVAudioSession.sharedInstance().setActive(true)
                self?.resume("interruption ended")
            },
        ]
    }

    private var observers: [NSObjectProtocol] = []
    /// Why the engine couldn't come back (for the core's log, NativeVoice's diag); empty when it's fine.
    private(set) var lastFailure = ""

    /// The engine again after iOS stopped it: the mic tap for the route there is now, then the players, and only once
    /// the engine is really running (play() on a stopped engine is a crash, not an error).
    private func resume(_ why: String) {
        guard running else { return }
        engine.inputNode.removeTap(onBus: 0)
        installMicTap()
        do {
            try engine.start()
        } catch {
            lastFailure = "\(why): \(error.localizedDescription)"
            return
        }
        guard engine.isRunning else { lastFailure = "\(why): engine not running"; return }
        lastFailure = ""
        voice.play()
        music.play()
    }

    /// The mic, framed for the server. The converter is made from the first real buffer's format: asked up front, on
    /// the very first run (before iOS had the mic permission) the format was empty and no frame ever went up.
    private func installMicTap() {
        let input = engine.inputNode
        // A route with no usable mic (a Bluetooth speaker or car that only plays): no tap until there is one, instead
        // of tapping a 0-channel input.
        let hardware = input.inputFormat(forBus: 0)
        guard hardware.sampleRate > 0, hardware.channelCount > 0 else { micMissing = true; return }
        micMissing = false
        input.installTap(onBus: 0, bufferSize: 1024, format: nil) { [weak self] buffer, _ in
            guard let self else { return }
            self.micLevel = Self.level(buffer)
            if self.framer == nil || self.framerFormat != buffer.format {
                self.framer = MicFramer(input: buffer.format)
                self.framerFormat = buffer.format
            }
            for frame in self.framer?.frames(from: buffer) ?? [] {
                self.framesOut += 1
                self.onFrame?(frame)
            }
        }
    }

    /// For the server's log: what the mic looks like and how much has gone up.
    private(set) var micMissing = false

    var micReport: String {
        let f = framerFormat
        return "\(Int(f?.sampleRate ?? 0)) Hz x\(f?.channelCount ?? 0), \(framesOut) frames" + (micMissing ? ", no mic on this route" : "")
            + (lastFailure.isEmpty ? "" : ", restart failed (\(lastFailure))")
    }

    @MainActor
    func stop() {
        guard running else { return }
        observers.forEach { NotificationCenter.default.removeObserver($0) }
        observers = []
        engine.inputNode.removeTap(onBus: 0)
        engine.mainMixerNode.removeTap(onBus: 0)
        engine.stop()
        running = false
        music.stop()  // what's queued goes; the next music starts from a fresh preroll
        musicHeld = []
        musicEnds = 0
        stopVoice()
        Self.playbackOnly()  // music on this iPhone goes back to AirPods in full quality
    }

    /// Playback only: what the app runs with while voice mode is closed.
    static func playbackOnly() {
        let session = AVAudioSession.sharedInstance()
        try? session.setCategory(.playback, mode: .default, options: [])
        try? session.setActive(true)
    }

    // ---- her voice ----

    /// One WAV piece of her reply, queued after what's playing; its length (for the page's captions).
    @MainActor
    func playVoice(_ piece: WAVPiece) -> Double {
        guard running, let buffer = convert(piece) else { return 0 }
        schedule(buffer)
        return Double(buffer.frameLength) / Self.rate
    }

    @MainActor
    private func schedule(_ buffer: AVAudioPCMBuffer) {
        let gen = generation
        pending += 1
        voice.scheduleBuffer(buffer, completionCallbackType: .dataPlayedBack) { [weak self] _ in
            DispatchQueue.main.async {
                guard let self, self.generation == gen else { return }
                self.pending = max(0, self.pending - 1)
                self.checkDrained()
            }
        }
        if !started {
            started = true
            onFirstPlayed?()
        }
    }

    /// The server's audio_end: once everything queued has played, the reply is over.
    @MainActor
    func markEnd() {
        ended = true
        checkDrained()
    }

    @MainActor
    private func checkDrained() {
        guard ended, pending == 0 else { return }
        ended = false
        started = false
        onDrained?()
    }

    /// Talked over, interrupted, or the page stopped her: silence now, and forget what was queued.
    @MainActor
    func stopVoice() {
        generation += 1
        voice.stop()
        if running && engine.isRunning { voice.play() }
        pending = 0
        ended = false
        started = false
    }

    // ---- the Mac's music on a stand ("MUS0" + 24 kHz mono int16) ----

    // As the Pi holds it (2026-12-24): frames were played the moment they came, so Wi-Fi jitter was a gap and a burst
    // after a stall was delay that never went away. Now it starts once MUSIC_PREROLL is in (and again after running
    // dry), and frames past MUSIC_MAX ahead are dropped. Kept by the clock, not by completion callbacks, which a
    // route change can drop.
    private static let musicPreroll: TimeInterval = 0.4
    private static let musicMax: TimeInterval = 1.2
    private var musicEnds: TimeInterval = 0           // when what's scheduled runs out
    private var musicHeld: [AVAudioPCMBuffer] = []    // waiting for the preroll
    private(set) var musicFrames = 0, musicDropped = 0  // for the core's log (NativeVoice's diag)
    var musicGain: Float { music.volume }

    func playMusic(_ pcm: Data) {
        guard running else { return }
        musicFrames += 1
        let n = pcm.count / 2
        guard n > 0, let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(n)) else { return }
        buffer.frameLength = AVAudioFrameCount(n)
        let out = buffer.floatChannelData![0]
        pcm.withUnsafeBytes { raw in
            let s = raw.bindMemory(to: Int16.self)
            for i in 0..<n { out[i] = Float(Int16(littleEndian: s[i])) / 32768 }
        }
        let now = ProcessInfo.processInfo.systemUptime
        let seconds = Double(n) / Self.rate
        if musicEnds > now {  // playing: keep it going, unless it's already too far ahead
            guard musicEnds - now < Self.musicMax else { musicDropped += 1; return }
            music.scheduleBuffer(buffer)
            musicEnds += seconds
            return
        }
        musicHeld.append(buffer)  // ran dry (or just starting): wait for a cushion
        let held = musicHeld.reduce(0.0) { $0 + Double($1.frameLength) / Self.rate }
        guard held >= Self.musicPreroll else { return }
        musicHeld.forEach { music.scheduleBuffer($0) }
        musicHeld = []
        musicEnds = now + held
    }

    func duckMusic(_ gain: Double) { music.volume = Float(max(0, min(1, gain))) }
    /// He's talking over her (voice_ws SOFT_BARGE): her voice down to a murmur, or back up.
    func duckVoice(_ gain: Double) { voice.volume = Float(max(0, min(1, gain))) }

    // ---- alarms and cues ----

    /// His alarm sound before her first words (it's queued on her player, so they follow it).
    @MainActor
    func playAlarm(_ wav: Data, name: String, gain: Double) -> Double {
        if alarms[name] == nil, let piece = WAVPiece(wav), let buffer = convert(piece) { alarms[name] = buffer }
        guard running, let buffer = alarms[name], gain > 0 else { return 0 }
        let copy = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: buffer.frameLength)!
        copy.frameLength = buffer.frameLength
        for i in 0..<Int(buffer.frameLength) { copy.floatChannelData![0][i] = buffer.floatChannelData![0][i] * Float(gain) }
        schedule(copy)
        return Double(copy.frameLength) / Self.rate
    }

    func hasAlarm(_ name: String) -> Bool { alarms[name] != nil }

    @MainActor
    func cue(_ name: String) {
        switch name {
        case "ping":
            ping = ping ?? Self.player("thursday-ping")
            ping?.currentTime = 0
            ping?.play()
        case "thinking-start":
            thinking = thinking ?? Self.player("thursday-thinking")
            thinking?.numberOfLoops = -1
            thinking?.currentTime = 0
            thinking?.play()
        case "thinking-stop":
            thinking?.stop()
        default:
            break
        }
    }

    // ---- helpers ----

    private func convert(_ piece: WAVPiece) -> AVAudioPCMBuffer? {
        guard let source = piece.buffer() else { return nil }
        if source.format.sampleRate == Self.rate && source.format.channelCount == 1 { return source }
        guard let converter = AVAudioConverter(from: source.format, to: format) else { return nil }
        let capacity = AVAudioFrameCount(Double(source.frameLength) * Self.rate / source.format.sampleRate + 64)
        guard let out = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: capacity) else { return nil }
        final class Once: @unchecked Sendable { var fed = false }
        let once = Once()
        var error: NSError?
        converter.convert(to: out, error: &error) { _, status in
            if once.fed { status.pointee = .endOfStream; return nil }
            once.fed = true
            status.pointee = .haveData
            return source
        }
        return error == nil ? out : nil
    }

    private static func player(_ name: String) -> AVAudioPlayer? {
        guard let url = Bundle.main.url(forResource: name, withExtension: "wav") else { return nil }
        return try? AVAudioPlayer(contentsOf: url)
    }

    private static func level(_ buffer: AVAudioPCMBuffer) -> Float {
        guard let data = buffer.floatChannelData?[0], buffer.frameLength > 0 else { return 0 }
        var sum: Float = 0
        for i in 0..<Int(buffer.frameLength) { sum += data[i] * data[i] }
        let rms = (sum / Float(buffer.frameLength)).squareRoot()
        return min(1, max(0, (20 * log10(max(rms, 1e-6)) + 60) / 50))  // -60..-10 dBFS -> 0..1
    }
}
