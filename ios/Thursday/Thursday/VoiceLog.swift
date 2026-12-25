import Foundation

/// What voice mode's sound and the music did, kept in the app so it can be read later over the cable, however the app
/// was opened or closed (2026-12-24). States, error codes and kinds of audio device only: never words, audio, names or
/// logins. At most ~200 KB; the oldest half goes first.
///   xcrun devicectl device copy from --device <id> --domain-type appDataContainer \
///     --domain-identifier io.github.daniel52510.thursday --source "Library/Application Support/voice.log" --destination .
enum VoiceLog {
    private static let queue = DispatchQueue(label: "thursday.voice-log", qos: .utility)
    private static let limit = 200_000
    private static let file = URL.applicationSupportDirectory.appending(path: "voice.log")

    static func write(_ line: String) {
        let now = Date()
        NSLog("THURSDAY %@", line)
        queue.async {
            let text = now.formatted(.iso8601.year().month().day().time(includingFractionalSeconds: true)) + " " + line + "\n"
            append(Data(text.utf8))
        }
    }

    private static func append(_ data: Data) {
        try? FileManager.default.createDirectory(at: .applicationSupportDirectory, withIntermediateDirectories: true)
        guard let handle = try? FileHandle(forWritingTo: file) else {
            try? data.write(to: file)
            return
        }
        defer { try? handle.close() }
        guard let size = try? handle.seekToEnd() else { return }
        try? handle.write(contentsOf: data)
        if size + UInt64(data.count) > limit, let all = try? Data(contentsOf: file) {
            let half = all.suffix(limit / 2)
            let start = half.firstIndex(of: 0x0A).map { half.index(after: $0) } ?? half.startIndex  // a whole line
            try? Data(half[start...]).write(to: file, options: .atomic)
        }
    }
}
