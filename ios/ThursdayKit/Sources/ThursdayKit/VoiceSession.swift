import Foundation

/// The voice session's rules, with no I/O: the same ones the web page follows (static/index.html setVoiceState,
/// startListening, the stand-mode pieces), so the app behaves like voice mode and can be checked without a phone.
/// Feed it what happened (`Input`); it answers with what to do (`Command`).
public struct VoiceSession: Sendable {
    public enum Input: Equatable, Sendable {
        case connected
        case disconnected
        case server(ServerEvent)
        /// The app's audio is running (the mic is live), or iOS has taken it (a call, Siri, another app).
        case audio(live: Bool)
        /// Her last WAV of the reply has finished playing.
        case playbackFinished(underruns: Int, dryMs: Int)
        case firstAudioPlayed
        /// "Hey THURSDAY", heard on the phone.
        case wakeWord
        case tapMic
        case tapOrb
        case setStand(Bool)
    }

    public enum Command: Equatable, Sendable {
        case send(ClientMessage)
        case stopHerAudio
        case ping
        case haptic(Haptic)
        case listenForWakeWord(Bool)
    }

    public enum Haptic: Equatable, Sendable { case heard, thinking, done }

    public private(set) var state: VoiceState = .offline
    public private(set) var muted = false
    public private(set) var stand = false
    public private(set) var audioLive = false
    public var conversationID: String?
    public var timeZone: String? = TimeZone.current.identifier
    private var connected = false

    public init(stand: Bool = false) { self.stand = stand }

    /// While these, the mic streams to the server (a stand waits on the phone's own wake word instead).
    public var streamsMic: Bool { !muted && [.listening, .thinking, .speaking].contains(state) }

    public mutating func handle(_ input: Input) -> [Command] {
        switch input {
        case .connected:
            connected = true
            var out: [Command] = [.send(.hello)]
            if stand { out.append(.send(.stand(on: true))) }
            state = .idle
            return out + settle(previous: .offline)
        case .disconnected:
            connected = false
            state = .offline
            return [.stopHerAudio, .listenForWakeWord(false)]
        case .audio(let live):
            audioLive = live
            if !live { state = connected ? .paused : .offline; return [.stopHerAudio, .listenForWakeWord(false)] }
            if state == .paused { state = .idle; return settle(previous: .paused) }
            return []
        case .server(let event):
            return server(event)
        case .firstAudioPlayed:
            return [.send(.playbackStarted)]
        case let .playbackFinished(u, d):
            return state == .speaking ? [.send(.playbackEnded(underruns: u, dryMs: d))] : []
        case .wakeWord:
            guard state == .wake else { return [] }
            state = .idle
            return [.ping, .haptic(.heard), .listenForWakeWord(false)] + startListening(followUp: false)
        case .tapMic:
            if state == .speaking || state == .thinking { return [.stopHerAudio, .send(.interrupt)] }
            if state == .wake { state = .idle; return [.ping, .listenForWakeWord(false)] + startListening(followUp: false) }
            muted.toggle()
            if muted { return state == .listening ? [.send(.stop)] : [] }
            return state == .idle ? [.ping] + startListening(followUp: false) : []  // unmuted: a ping, never a hello
        case .tapOrb:
            if state == .speaking || state == .thinking { return [.stopHerAudio, .send(.interrupt)] }
            if state == .wake { state = .idle; return [.ping, .listenForWakeWord(false)] + startListening(followUp: false) }
            return []
        case .setStand(let on):
            stand = on
            var out: [Command] = connected ? [.send(.stand(on: on))] : []
            if on, state == .idle || state == .listening { state = .idle; out += settle(previous: .idle) }
            if !on, state == .wake { state = .idle; out += [.listenForWakeWord(false)] + startListening(followUp: false) }
            return out
        }
    }

    private mutating func server(_ event: ServerEvent) -> [Command] {
        switch event {
        case .state(let next):
            let previous = state
            guard next != previous else { return [] }
            if previous == .wake && next == .idle { return [] }  // the server is idle while a stand waits: stay waiting
            state = next
            switch next {
            case .idle: return settle(previous: previous)
            case .thinking: return [.haptic(.thinking)]
            default: return []
            }
        case .bargeIn:
            return [.stopHerAudio]
        case .conversation(let id, _):
            conversationID = id
            return []
        case .wake:
            return handle(.wakeWord)
        case .announce(let alarm):
            return alarm ? [] : [.ping]  // she's about to speak first: a soft ping
        default:
            return []
        }
    }

    /// Back to idle: listen again, or on a stand wait for "Hey THURSDAY" (right after her reply: a follow-up window).
    private mutating func settle(previous: VoiceState) -> [Command] {
        guard connected, !muted, state == .idle else { return [] }
        guard audioLive else { state = .paused; return [] }
        if stand && previous != .speaking {
            state = .wake
            return [.listenForWakeWord(true)]
        }
        return startListening(followUp: stand && previous == .speaking)
    }

    private mutating func startListening(followUp: Bool) -> [Command] {
        guard connected, !muted, audioLive, state == .idle else { return [] }
        state = .listening
        return [.send(.start(conversationID: conversationID, followUp: followUp, timeZone: timeZone))]
    }
}

/// "Hey THURSDAY": the satellite's rule on the model's scores (0..1 per 80 ms): the threshold, twice in a row.
public struct WakeGate: Sendable {
    public let threshold: Float
    public let frames: Int
    private var run = 0

    public init(threshold: Float = 0.4, frames: Int = 2) {
        self.threshold = threshold
        self.frames = frames
    }

    /// True once, on the score that completes the run.
    public mutating func feed(_ score: Float) -> Bool {
        run = score >= threshold ? run + 1 : 0
        if run >= frames { run = 0; return true }
        return false
    }

    public mutating func reset() { run = 0 }
}
