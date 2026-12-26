import Foundation

/// What the app says on the voice socket (voice_ws.py's protocol, the same one the web page speaks).
public enum ClientMessage: Equatable, Sendable {
    /// Start a listening window. `followUp`: it opened by itself after her reply (the satellite's rule: talk not meant
    /// for her lets it pass).
    case start(conversationID: String?, followUp: Bool, timeZone: String?)
    case playbackStarted
    case playbackEnded(underruns: Int, dryMs: Int)
    case interrupt
    case stop
    /// This device: an iPhone that can run its own wake word and people check.
    case hello
    case stand(on: Bool)
    case camera(on: Bool, watch: Bool)
    case frame(jpegBase64: String, purpose: String)
    case diag(step: String, extra: [String: String])

    public var json: Data {
        var body: [String: Any]
        switch self {
        case let .start(cid, followUp, tz):
            body = ["type": "start", "chunked": true, "follow_up": followUp]
            if let cid { body["conversation_id"] = cid }
            if let tz { body["context"] = ["timezone": tz] }
        case .playbackStarted: body = ["type": "playback_started"]
        case let .playbackEnded(u, d): body = ["type": "playback_ended", "underruns": u, "dry_ms": d]
        case .interrupt: body = ["type": "interrupt"]
        case .stop: body = ["type": "stop"]
        case .hello: body = ["type": "hello", "role": "ios", "wake": "device"]
        case let .stand(on): body = ["type": "stand", "on": on]
        case let .camera(on, watch): body = ["type": "camera", "on": on, "watch": watch]
        case let .frame(jpeg, purpose): body = ["type": "frame", "jpeg": jpeg, "purpose": purpose]
        case let .diag(step, extra): body = ["type": "diag", "step": step].merging(extra) { a, _ in a }
        }
        return (try? JSONSerialization.data(withJSONObject: body, options: [.sortedKeys])) ?? Data()
    }
}

/// What the server says. Anything new or unknown is kept as `.other` and ignored, never a crash.
public enum ServerEvent: Equatable, Sendable {
    case state(VoiceState)
    case transcript(String)
    case reply(String)
    case caption(text: String, charsPerSecond: Double)
    case audioEnd(chunks: Int)
    case bargeIn
    case duck(gain: Double)
    case conversation(id: String, title: String?)
    case wake
    case stand(on: Bool, error: String?)
    case watch(paused: Bool)
    case announce(alarm: Bool)
    case error(stage: String, message: String)
    case other(String)

    public static func decode(_ data: Data) -> ServerEvent? {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let type = obj["type"] as? String else { return nil }
        let text = obj["text"] as? String ?? ""
        switch type {
        case "state": return VoiceState(rawValue: obj["state"] as? String ?? "").map(ServerEvent.state) ?? .other("state")
        case "transcript": return .transcript(text)
        case "reply": return .reply(text)
        case "caption": return .caption(text: text, charsPerSecond: (obj["cps"] as? NSNumber)?.doubleValue ?? 14)
        case "audio_end": return .audioEnd(chunks: (obj["chunks"] as? NSNumber)?.intValue ?? 0)
        case "barge_in": return .bargeIn
        case "duck": return .duck(gain: (obj["gain"] as? NSNumber)?.doubleValue ?? 1)
        case "conversation":
            guard let id = obj["id"] as? String else { return .other(type) }
            return .conversation(id: id, title: obj["title"] as? String)
        case "wake": return .wake
        case "stand": return .stand(on: obj["on"] as? Bool ?? false, error: obj["error"] as? String)
        case "watch": return .watch(paused: obj["paused"] as? Bool ?? false)
        case "alarm": return .announce(alarm: obj["alarm"] as? Bool ?? false)
        case "error": return .error(stage: obj["stage"] as? String ?? "", message: obj["message"] as? String ?? "")
        default: return .other(type)
        }
    }
}

/// The server's states, plus the app's own: waiting on a stand, iOS holding the audio, no connection.
public enum VoiceState: String, Equatable, Sendable {
    case idle, listening, thinking, speaking
    case wake, paused, offline
}

/// A binary message from the server: one WAV piece of her voice, or the Mac's music: "MUS0" + 24 kHz PCM, or
/// "MUA0" + AAC when the app asked for it (AacMusic).
public enum ServerAudio: Equatable, Sendable {
    case voice(Data)
    case music(Data)
    case aac(Data)

    public static func classify(_ data: Data) -> ServerAudio {
        guard data.count >= 4 else { return .voice(data) }
        if data.prefix(4).elementsEqual("MUS0".utf8) { return .music(data.dropFirst(4)) }
        if data.prefix(4).elementsEqual("MUA0".utf8) { return .aac(data.dropFirst(4)) }
        return .voice(data)
    }
}
