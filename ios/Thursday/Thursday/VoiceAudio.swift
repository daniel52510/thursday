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

    /// Starting, restarting and stopping block (iOS's audio service, the first sound): all here, in order, so the app
    /// never freezes on them.
    private static let queue = DispatchQueue(label: "thursday.voice-audio", qos: .userInitiated)
    private let turn = Counter()  // moves with every start and stop: a start that was overtaken gives up
    private let format = AVAudioFormat(standardFormatWithSampleRate: VoiceAudio.rate, channels: 1)!
    private var framer: MicFramer?
    private var framerFormat: AVAudioFormat?
    private var framesOut = 0

    /// From the audio thread: one 32 ms mic frame.
    var onFrame: (@Sendable (Data) -> Void)?
    var onFirstPlayed: (() -> Void)?
    var onDrained: (() -> Void)?
    /// The audio went away (a call, a route change) and didn't come back.
    var onFailed: (() -> Void)?
    /// Starting took letting go of iOS's audio, which pauses music on this iPhone: time to play it again.
    var onReleased: (() -> Void)?

    // Main thread only.
    private var graph: VoiceGraph?
    private var wanted = false, interrupted = false, restarting = false, again = false
    private var configChange: NSObjectProtocol?
    private(set) var musicGain: Float = 1
    private var voiceGain: Float = 1
    /// He paused or skipped: silent at the tap, before the Mac's sound catches up (PhoneMusic.onVolume).
    var musicHushed = false { didSet { setMusicVolume() } }
    private var pending = 0, ended = false, started = false, generation = 0
    /// Her pieces that came while the engine was being swapped: played, in order, once the new one is up.
    private var heldVoice: [AVAudioPCMBuffer] = []
    private var ping: AVAudioPlayer?, thinking: AVAudioPlayer?
    private var alarms: [String: AVAudioPCMBuffer] = [:]

    // Levels for the planet (0...1), written from the audio threads.
    private(set) var micLevel: Float = 0
    private(set) var outLevel: Float = 0

    /// Waiting for "Hey THURSDAY" and talking run on the same engine: there's nothing to start when he says it, and with the
    /// phone locked iOS may not let a stopped one start again. While it waits, other apps keep their sound, and
    /// Bluetooth headphones keep their good quality (their own mic would turn it into a phone call's).
    private(set) var waiting = false
    /// The plain mic, no echo cancellation. With it on, iOS treats the phone as on a call for as long as it runs: with
    /// THURSDAY only waiting, the volume buttons no longer moved other apps' sound (2026-12-26). So it's on only from
    /// just before she speaks (aboutToSpeak) until the conversation is over (rest).
    private var plain = false
    private var wantsEcho: Bool { !plain && !Self.onBluetooth }
    var running: Bool { graph?.engine.isRunning == true }

    /// Throws when iOS doesn't give us the audio, and CancellationError when a stop (or a newer start) came meanwhile.
    /// `woken`: "Hey THURSDAY" opened it, so it carries on exactly as it is.
    @MainActor
    func start(waiting wait: Bool = false, woken: Bool = false) async throws {
        if graph != nil {
            // Tapped open while it waited: his headphones' mic and the sound to himself need an engine of their own.
            guard waiting, !wait, !woken, Self.onBluetooth || AVAudioSession.sharedInstance().isOtherAudioPlaying else { return }
            stop(restore: false)
        }
        waiting = wait || woken
        plain = wait
        let mine = turn.add(), shared = waiting, echo = wantsEcho
        wanted = true
        interrupted = AudioHold.shared.held
        do {
            let fresh = try await onQueue { try self.build(mine, shared: shared, echo: echo) }
            guard turn.value == mine else {
                Self.queue.async { fresh.tearDown() }
                throw CancellationError()
            }
            adopt(fresh)
            if plain != wait { restart("echo cancellation \(wantsEcho ? "on" : "off"): it changed while starting") }
        } catch {
            if turn.value == mine {
                wanted = false
                Self.queue.async { Self.playbackOnly() }
            }
            throw error
        }
        // A call or Siri took the audio; when it's back, so are we.
        AudioHold.shared.listen("voice") { [weak self] taken in
            self?.interrupted = taken
            if !taken { self?.restart() }
        }
    }

    /// A fresh engine that really runs, in up to three tries, each undoing another thing that can keep it silent
    /// (2026-12-24: 18 plain retries in a row all stayed silent): 1 as is; 2 after letting go of iOS's audio
    /// altogether; 3 also without echo cancellation (she may hear herself on the speaker, but voice works). Bluetooth
    /// headphones start without it: with it, iOS kept stopping the engine there (his log), and they don't echo. On the queue.
    private func build(_ mine: Int, shared: Bool, echo: Bool) throws -> VoiceGraph {
        var failure: Error = CancellationError(), released = false
        defer { if released { DispatchQueue.main.async { self.onReleased?() } } }
        VoiceLog.write("audio: before: \(Self.sessionReport)")
        for attempt in 1...3 {
            guard turn.value == mine else { throw CancellationError() }
            if attempt > 1 {
                released = true
                do { try AVAudioSession.sharedInstance().setActive(false) }
                catch { VoiceLog.write("audio: release: \(error)") }  // still let go, iOS says
                Thread.sleep(forTimeInterval: 0.15)
            }
            // First, so the route is known: AirPods as a headset (their mic and their sound) while voice mode records; the
            // speaker when nothing's in.
            let ready = Result {
                let session = AVAudioSession.sharedInstance()
                try session.setCategory(.playAndRecord, mode: .default, options: Self.options(shared: shared))
                try? session.setAllowHapticsAndSystemSoundsDuringRecording(true)  // iOS mutes haptics while the mic is on
                try session.setActive(true)
            }
            let graph = VoiceGraph(attempt: attempt, echoCancel: echo && attempt < 3 && !Self.onBluetooth, onMic: { [weak self] in self?.mic($0) },
                                   onOut: { [weak self] in self?.outLevel = Self.level($0) })
            do {
                try ready.get()
                try graph.start(format: format)
                guard turn.value == mine else { graph.tearDown(); throw CancellationError() }
                VoiceLog.write("audio: start \(attempt) ok: \(graph.report); \(Self.sessionReport)")
                return graph
            } catch {
                if error is CancellationError { throw error }
                VoiceLog.write("audio: start \(attempt) failed: \(error); \(graph.report); \(Self.sessionReport)")
                graph.tearDown()
                failure = error
            }
        }
        throw failure
    }

    private static func options(shared: Bool) -> AVAudioSession.CategoryOptions {
        shared ? [.defaultToSpeaker, .allowBluetoothA2DP, .mixWithOthers] : [.defaultToSpeaker, .allowBluetoothHFP, .allowBluetoothA2DP]
    }

    /// She'll speak soon (he has finished his question): echo cancellation on, so he can talk over her. The swap takes about
    /// 0.7 s on his iPhone, while she thinks; words of hers that come sooner wait for it.
    @MainActor
    func aboutToSpeak() { setPlain(false) }

    @MainActor
    private func setPlain(_ on: Bool) {
        guard plain != on else { return }
        plain = on
        guard wanted, let graph, graph.echoCancel != wantsEcho else { return }
        restart("echo cancellation \(wantsEcho ? "on: she's about to speak" : "off: only waiting")")
    }

    /// The conversation is over and it goes back to waiting: nothing of it left to play, and the plain mic again.
    @MainActor
    func rest() {
        stopVoice()
        musicHeld = []; musicEnds = 0
        musicGain = 1; voiceGain = 1
        thinking?.stop()
        let share = !waiting
        waiting = true
        guard let graph else { return setPlain(true) }  // in the middle of a swap: another follows it
        graph.voice.volume = 1
        graph.music.stop()
        setMusicVolume()
        Self.queue.async {
            _ = graph.play(graph.music)
            // A route this changes stops the engine, and the observer starts it again.
            if share { try? AVAudioSession.sharedInstance().setCategory(.playAndRecord, mode: .default, options: Self.options(shared: true)) }
        }
        setPlain(true)
    }

    /// It should be running and isn't, and nobody says why: once more.
    @MainActor
    func nudge() { if wanted, !running { restart() } }

    private static var onBluetooth: Bool {
        let kinds: Set<AVAudioSession.Port> = [.bluetoothHFP, .bluetoothA2DP, .bluetoothLE]
        return AVAudioSession.sharedInstance().currentRoute.outputs.contains { kinds.contains($0.portType) }
    }

    /// The kind of route, never a device's name.
    private static var sessionReport: String {
        let s = AVAudioSession.sharedInstance(), route = s.currentRoute
        return "\(s.category.rawValue)/\(s.mode.rawValue), in \(route.inputs.map(\.portType.rawValue)), "
            + "out \(route.outputs.map(\.portType.rawValue)), \(Int(s.sampleRate)) Hz, "
            + "other audio \(s.isOtherAudioPlaying), mic available \(s.isInputAvailable)"
    }

    @MainActor
    private func adopt(_ fresh: VoiceGraph) {
        graph = fresh
        setMusicVolume()
        fresh.voice.volume = voiceGain
        musicHeld = []; musicEnds = 0  // a new engine has nothing queued
        if let configChange { NotificationCenter.default.removeObserver(configChange) }
        // AirPods in or out, a route change: the engine stops itself with new formats; start it again.
        configChange = NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange,
                                                              object: fresh.engine, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.restart() }
        }
        if !fresh.engine.isRunning { restart() }  // it changed before we were listening
    }

    /// The same engine again; if it doesn't come back, a new one; if that doesn't either, onFailed.
    @MainActor
    private func restart(_ why: String = "stopped by iOS (route change or call), starting it again") {
        guard wanted, !interrupted else { return }  // during a call: when it ends
        VoiceLog.write("audio: \(why)")
        guard !restarting else { again = true; return }
        restarting = true
        let mine = turn.value, was = plain
        Task { @MainActor in
            await self.bringBack(mine)
            self.restarting = false
            let more = self.again
            self.again = false
            // Stopped again meanwhile, or the conversation ended (or began) in the middle of the swap.
            if more && self.graph?.engine.isRunning != true || self.plain != was { self.restart() }
            if !self.restarting { self.playHeld() }
        }
    }

    @MainActor
    private func bringBack(_ mine: Int) async {
        let old = graph, echo = wantsEcho
        if let old, (try? await onQueue({ () throws -> Void in
            // Headphones in or out, or she's about to speak: echo cancellation has to follow, on a new engine.
            if old.echoCancel != echo { throw VoiceGraph.Failure.silent }
            try old.resume()
        })) != nil { return }
        guard turn.value == mine, !interrupted else { return }
        let shared = waiting
        graph = nil  // her words meanwhile are dropped, not queued on an engine that's going
        do {
            let fresh = try await onQueue {
                old?.tearDown()
                return try self.build(mine, shared: shared, echo: echo)
            }
            guard turn.value == mine else {
                Self.queue.async { fresh.tearDown() }
                return
            }
            adopt(fresh)
        } catch {
            guard turn.value == mine else { return }
            if !interrupted { onFailed?() }
        }
    }

    private func onQueue<T: Sendable>(_ work: @escaping @Sendable () throws -> T) async throws -> T {
        try await withCheckedThrowingContinuation { done in
            Self.queue.async { done.resume(with: Result(catching: work)) }
        }
    }

    /// The mic, framed for the server. The converter is made from the first real buffer's format: asked up front, on
    /// the very first run (before iOS had the mic permission) the format was empty and no frame ever went up.
    private func mic(_ buffer: AVAudioPCMBuffer) {
        micLevel = Self.level(buffer)
        if framer == nil || framerFormat != buffer.format {
            framer = MicFramer(input: buffer.format)
            framerFormat = buffer.format
        }
        for frame in framer?.frames(from: buffer) ?? [] {
            framesOut += 1
            onFrame?(frame)
        }
    }

    /// For the server's log: what the mic looks like and how much has gone up.
    @MainActor
    var micReport: String {
        let f = framerFormat
        return "\(Int(f?.sampleRate ?? 0)) Hz x\(f?.channelCount ?? 0), \(framesOut) frames, start \(graph?.attempt ?? 0), echo \(graph?.echoCancel == false ? "off" : "on")"
            + (graph?.micMissing == true ? ", no mic on this route" : "")
    }

    /// `restore`: back to plain playback after; not when another start follows at once.
    @MainActor
    func stop(restore: Bool = true) {
        guard wanted else { return }
        wanted = false
        waiting = false
        turn.add()
        let old = graph
        old?.voice.stop()  // silent now; the rest can take its time
        old?.music.stop()
        graph = nil
        musicHeld = []; musicEnds = 0  // the next music starts from a fresh preroll
        stopVoice()
        if let configChange { NotificationCenter.default.removeObserver(configChange) }
        configChange = nil
        AudioHold.shared.unlisten("voice")
        Self.queue.async {
            old?.tearDown()
            if restore { Self.playbackOnly() }  // music on this iPhone goes back to AirPods in full quality
        }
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
        guard graph != nil || restarting, let buffer = convert(piece) else { return 0 }
        schedule(buffer)
        return Double(buffer.frameLength) / Self.rate
    }

    @MainActor
    private func schedule(_ buffer: AVAudioPCMBuffer) {
        aboutToSpeak()  // an alarm, a reminder: nobody was thinking first
        guard !restarting else { heldVoice.append(buffer); return }
        guard let graph else { return }
        let gen = generation
        pending += 1
        graph.voice.scheduleBuffer(buffer, completionCallbackType: .dataPlayedBack) { [weak self] _ in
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

    /// The swap is done. If it gave no engine, they're dropped, and the reply still ends for the server.
    @MainActor
    private func playHeld() {
        let buffers = heldVoice
        guard !buffers.isEmpty else { return }
        heldVoice = []
        buffers.forEach(schedule)
        checkDrained()
    }

    /// The server's audio_end: once everything queued has played, the reply is over.
    @MainActor
    func markEnd() {
        ended = true
        checkDrained()
    }

    @MainActor
    private func checkDrained() {
        guard ended, pending == 0, heldVoice.isEmpty else { return }
        ended = false
        started = false
        onDrained?()
    }

    /// Talked over, interrupted, or the page stopped her: silence now, and forget what was queued.
    @MainActor
    func stopVoice() {
        generation += 1
        heldVoice = []
        if let graph {
            graph.voice.stop()
            Self.queue.async { [weak self] in  // ready for her next words
                guard !graph.play(graph.voice) else { return }
                DispatchQueue.main.async {
                    guard let self, self.graph === graph else { return }
                    self.restart()
                }
            }
        }
        pending = 0
        ended = false
        started = false
    }

    // ---- the Mac's music on a stand ("MUS0" + 24 kHz mono int16) ----

    // As the Pi holds it (2026-12-24): frames were played the moment they came, so Wi-Fi jitter was a gap and a burst
    // after a stall was delay that never went away. Now it starts once musicPreroll is in (and again after running
    // dry), and frames past musicMax ahead are dropped. Kept by the clock, not by completion callbacks, which a
    // route change can drop.
    private static let musicPreroll: TimeInterval = 0.4
    private static let musicMax: TimeInterval = 1.2
    private var musicEnds: TimeInterval = 0           // when what's scheduled runs out
    private var musicHeld: [AVAudioPCMBuffer] = []    // waiting for the preroll
    private(set) var musicFrames = 0, musicDropped = 0  // for the core's log (NativeVoice's diag)
    /// Seconds of music queued here.
    var musicAhead: Double { max(0, musicEnds - ProcessInfo.processInfo.systemUptime) }

    @MainActor
    func playMusic(_ pcm: Data) {
        guard let graph else { return }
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
            graph.music.scheduleBuffer(buffer)
            musicEnds += seconds
            return
        }
        musicHeld.append(buffer)  // ran dry (or just starting): wait for a cushion
        let held = musicHeld.reduce(0.0) { $0 + Double($1.frameLength) / Self.rate }
        guard held >= Self.musicPreroll else { return }
        musicHeld.forEach { graph.music.scheduleBuffer($0) }
        musicHeld = []
        musicEnds = now + held
    }

    @MainActor
    func duckMusic(_ gain: Double) {
        musicGain = Float(max(0, min(1, gain)))
        setMusicVolume()
    }

    private func setMusicVolume() { graph?.music.volume = musicHushed ? 0 : musicGain }

    /// He's talking over her (voice_ws SOFT_BARGE): her voice down to a murmur, or back up.
    @MainActor
    func duckVoice(_ gain: Double) {
        voiceGain = Float(max(0, min(1, gain)))
        graph?.voice.volume = voiceGain
    }

    // ---- alarms and cues ----

    /// His alarm sound before her first words (it's queued on her player, so they follow it).
    @MainActor
    func playAlarm(_ wav: Data, name: String, gain: Double) -> Double {
        if alarms[name] == nil, let piece = WAVPiece(wav), let buffer = convert(piece) { alarms[name] = buffer }
        guard graph != nil || restarting, let buffer = alarms[name], gain > 0 else { return 0 }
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
