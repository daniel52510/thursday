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
        // Voice processing turns other audio (his music on this iPhone) far down by default: only a little here.
        engine.inputNode.voiceProcessingOtherAudioDuckingConfiguration =
            .init(enableAdvancedDucking: true, duckingLevel: .min)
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
        // AirPods in or out, a route change: the engine stops itself with new formats; start it again.
        NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine, queue: .main) {
            [weak self] _ in
            guard let self, self.running else { return }
            self.engine.inputNode.removeTap(onBus: 0)
            self.installMicTap()
            try? self.engine.start()
            self.voice.play()
            self.music.play()
        }
        NotificationCenter.default.addObserver(forName: AVAudioSession.interruptionNotification, object: nil, queue: .main) {
            [weak self] note in
            // A call or Siri took the audio; when it's back, so are we.
            guard let self, let raw = note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt,
                  AVAudioSession.InterruptionType(rawValue: raw) == .ended else { return }
            try? AVAudioSession.sharedInstance().setActive(true)
            try? self.engine.start()
            self.voice.play()
            self.music.play()
        }
    }

    /// The mic, framed for the server. The converter is made from the first real buffer's format: asked up front, on
    /// the very first run (before iOS had the mic permission) the format was empty and no frame ever went up.
    private func installMicTap() {
        let input = engine.inputNode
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
    var micReport: String {
        let f = framerFormat
        return "\(Int(f?.sampleRate ?? 0)) Hz x\(f?.channelCount ?? 0), \(framesOut) frames"
    }

    @MainActor
    func stop() {
        guard running else { return }
        engine.inputNode.removeTap(onBus: 0)
        engine.mainMixerNode.removeTap(onBus: 0)
        engine.stop()
        running = false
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
        if running { voice.play() }
        pending = 0
        ended = false
        started = false
    }

    // ---- the Mac's music on a stand ("MUS0" + 24 kHz mono int16) ----

    func playMusic(_ pcm: Data) {
        guard running else { return }
        let n = pcm.count / 2
        guard n > 0, let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(n)) else { return }
        buffer.frameLength = AVAudioFrameCount(n)
        let out = buffer.floatChannelData![0]
        pcm.withUnsafeBytes { raw in
            let s = raw.bindMemory(to: Int16.self)
            for i in 0..<n { out[i] = Float(Int16(littleEndian: s[i])) / 32768 }
        }
        music.scheduleBuffer(buffer)
    }

    func duckMusic(_ gain: Double) { music.volume = Float(max(0, min(1, gain))) }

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
