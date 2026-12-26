import Foundation
import Security
import WidgetKit

/// The home screen and StandBy widgets (phase 2c, 2026-12-24) ask THURSDAY themselves, so they stay current with the
/// app closed: the app shares how to reach her (the server and its login, the device token or the page's cookie) in
/// the app group's Keychain, and a widget asks /api/widget for everything at once. The last answer is kept in the app
/// group, so a widget never shows blank when the Mac can't be reached.
enum WidgetLink {
    static let group = "group.io.github.daniel52510.thursday"

    struct Key: Codable, Equatable {
        var server: URL
        var header: String  // Authorization or Cookie
        var value: String
    }

    private static var query: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: "com.thursday.widgets",
         kSecAttrAccount as String: "owner", kSecAttrAccessGroup as String: group]
    }

    /// The app, whenever it knows the login: written only when it changed.
    static func share(_ key: Key) {
        guard load() != key, let data = try? JSONEncoder().encode(key) else { return }
        SecItemDelete(query as CFDictionary)
        var add = query
        add[kSecValueData as String] = data
        add[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly  // StandBy runs locked
        SecItemAdd(add as CFDictionary, nil)
        WidgetCenter.shared.reloadAllTimelines()
    }

    static func load() -> Key? {
        var q = query
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var out: CFTypeRef?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess, let data = out as? Data else { return nil }
        return try? JSONDecoder().decode(Key.self, from: data)
    }

    private static func request(_ path: String) -> URLRequest? {
        guard let key = load() else { return nil }
        var req = URLRequest(url: key.server.appending(path: path), timeoutInterval: 8)
        req.setValue(key.value, forHTTPHeaderField: key.header)
        return req
    }

    /// Everything the widgets show, fresh; nil when the Mac can't be reached (then they show `cache`).
    static func fetch() async -> WidgetSnapshot? {
        guard let req = request("api/widget"), let (data, response) = try? await URLSession.shared.data(for: req),
              (response as? HTTPURLResponse)?.statusCode == 200, let snapshot = WidgetSnapshot(json: data) else { return nil }
        cache = snapshot
        return snapshot
    }

    /// The app, when something the widgets show may have changed: they're redrawn only when it really did.
    static func refresh() async {
        let before = cache
        if let now = await fetch(), now != before { WidgetCenter.shared.reloadAllTimelines() }
    }

    /// The music widget's buttons and Siri: pause, resume, next. False when the Mac didn't take it.
    @discardableResult
    static func music(_ action: String) async -> Bool {
        guard var req = request("api/music/control") else { return false }
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["action": action])
        guard let (_, response) = try? await URLSession.shared.data(for: req) else { return false }
        return (response as? HTTPURLResponse)?.statusCode == 200
    }

    enum Answer: Equatable { case reply(String), slow, unreachable, login, failed }

    /// "Ask THURSDAY" to Siri: one question, her answer in the words she'd say. The Mac keeps a follow-up within 10 minutes
    /// in the same conversation, and finishes an answer (in the chats) that Siri couldn't wait for.
    static func ask(_ question: String, with key: Key? = load(), patience: TimeInterval = 25) async -> Answer {
        guard let key else { return .login }
        var req = URLRequest(url: key.server.appending(path: "api/ask"), timeoutInterval: patience)
        req.httpMethod = "POST"
        req.setValue(key.value, forHTTPHeaderField: key.header)
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["text": String(question.prefix(2000))])
        do {
            let (data, response) = try await URLSession.shared.data(for: req)
            switch (response as? HTTPURLResponse)?.statusCode {
            case 200: break
            case 401, 403: return .login
            default: return .failed
            }
            let said = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["reply"] as? String ?? ""
            return said.isEmpty ? .failed : .reply(said)
        } catch let error as URLError where error.code == .timedOut {
            return .slow
        } catch { return .unreachable }
    }

    /// The current song's cover, written by the app (MusicArt) and drawn by the lock-screen card.
    static func artFile(_ name: String) -> URL? {
        FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: group)?.appending(path: name)
    }

    /// A button outside the app's page (a widget, a backup alarm's Stop), with the shared login.
    static func post(_ path: String, _ body: [String: Any] = [:]) async {
        guard var req = request(path) else { return }
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        _ = try? await URLSession.shared.data(for: req)
    }

    static var cache: WidgetSnapshot? {
        get {
            guard let data = UserDefaults(suiteName: group)?.data(forKey: "snapshot") else { return nil }
            return try? JSONDecoder().decode(WidgetSnapshot.self, from: data)
        }
        set { UserDefaults(suiteName: group)?.set(try? JSONEncoder().encode(newValue), forKey: "snapshot") }
    }
}

/// /api/widget's answer: the next alarm, timers, the music, today's weather and next event, her thought.
struct WidgetSnapshot: Codable, Equatable {
    var alarm: Date?
    var timers: [ThursdayActivity.Countdown] = []
    var connected = false
    var playing = false
    var title = ""
    var artist = ""
    var temps = ""          // "38° → 51°"
    var weatherNote = ""    // "Rain today"
    var event = ""
    var eventTime = ""      // "3:30"
    var eventStart: Date?
    var thought = false

    init() {}

    init?(json: Data) {
        guard let o = try? JSONSerialization.jsonObject(with: json) as? [String: Any] else { return nil }
        alarm = (o["alarm"] as? String).flatMap(Self.date)
        timers = (o["timers"] as? [[String: Any]] ?? []).compactMap { t in
            guard let ends = (t["ends"] as? NSNumber)?.doubleValue else { return nil }
            return .init(label: t["label"] as? String ?? "", ends: Date(timeIntervalSince1970: ends),
                         done: ((t["done"] as? NSNumber)?.doubleValue ?? 0) > 0)
        }
        let music = o["music"] as? [String: Any] ?? [:]
        connected = music["connected"] as? Bool ?? false
        playing = music["playing"] as? Bool ?? false
        title = music["title"] as? String ?? ""
        artist = music["artist"] as? String ?? ""
        let weather = o["weather"] as? [String: Any] ?? [:]
        temps = weather["temps"] as? String ?? ""
        weatherNote = weather["note"] as? String ?? ""
        let next = o["next"] as? [String: Any] ?? [:]
        event = next["title"] as? String ?? ""
        eventTime = next["time"] as? String ?? ""
        eventStart = (next["start"] as? String).flatMap(Self.date)
        thought = o["thought"] as? Bool ?? false
    }

    /// Python's isoformat(), with or without fractions of a second.
    static func date(_ text: String) -> Date? {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let d = f.date(from: text) { return d }
        f.formatOptions = [.withInternetDateTime]
        return f.date(from: text)
    }
}
