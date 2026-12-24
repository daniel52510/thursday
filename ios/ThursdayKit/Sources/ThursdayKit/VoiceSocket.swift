import Foundation

/// The voice socket: one connection to /ws/voice with the device token, reconnecting with backoff when it drops.
/// Everything that arrives comes out of `events`; JSON and mic frames go in with `send`.
public actor VoiceSocket {
    public enum Event: Sendable {
        case connected
        case disconnected(String)
        case server(ServerEvent)
        /// The same message as it came, for a client that hands it on as is (the app's page).
        case text(String)
        case audio(ServerAudio)
    }

    public nonisolated let events: AsyncStream<Event>
    private let continuation: AsyncStream<Event>.Continuation
    private let request: URLRequest
    private let session: URLSession
    private var task: URLSessionWebSocketTask?
    private var running = false
    private var attempt = 0

    public init(credentials: Credentials, session: URLSession = .shared) throws {
        guard let url = credentials.voiceURL else { throw PairingError.refused("Bad server address") }
        self.init(request: URLRequest(url: url), session: session)
    }

    /// A prepared request: the app's page logs in with a cookie, which rides along as a header.
    public init(request: URLRequest, session: URLSession = .shared) {
        self.request = request
        self.session = session
        (events, continuation) = AsyncStream.makeStream(of: Event.self, bufferingPolicy: .bufferingNewest(512))
    }

    public func start() {
        guard !running else { return }
        running = true
        Task { await self.loop() }
    }

    public func stop() {
        running = false
        task?.cancel(with: .goingAway, reason: nil)
        task = nil
        continuation.yield(.disconnected("stopped"))
    }

    public func send(_ message: ClientMessage) async {
        try? await task?.send(.string(String(decoding: message.json, as: UTF8.self)))
    }

    /// A message the page wrote, sent as it is.
    public func send(text: String) async {
        try? await task?.send(.string(text))
    }

    /// A mic frame (16 kHz int16): dropped while not connected, never queued (late audio is worse than none).
    public func send(frame: Data) async {
        try? await task?.send(.data(frame))
    }

    private func loop() async {
        while running {
            let t = session.webSocketTask(with: request)
            t.maximumMessageSize = 8 << 20  // a long WAV piece
            task = t
            t.resume()
            do {
                // The server says nothing until we do (hello), so a ping's pong is what proves the socket is open.
                try await withCheckedThrowingContinuation { (done: CheckedContinuation<Void, Error>) in
                    t.sendPing { error in if let error { done.resume(throwing: error) } else { done.resume() } }
                }
                attempt = 0
                continuation.yield(.connected)
                while running {
                    let message = try await t.receive()
                    switch message {
                    case .string(let s):
                        continuation.yield(.text(s))
                        if let ev = ServerEvent.decode(Data(s.utf8)) { continuation.yield(.server(ev)) }
                    case .data(let d):
                        continuation.yield(.audio(ServerAudio.classify(d)))
                    @unknown default:
                        break
                    }
                }
            } catch {
                continuation.yield(.disconnected(error.localizedDescription))
            }
            guard running else { break }
            attempt += 1
            let wait = min(15.0, 0.5 * pow(2, Double(min(attempt, 5))))  // 1, 2, 4, 8, 15 s
            try? await Task.sleep(for: .seconds(wait))
        }
    }
}
