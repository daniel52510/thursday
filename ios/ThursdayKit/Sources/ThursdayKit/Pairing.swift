import Foundation
#if canImport(Security)
import Security
#endif

/// Where THURSDAY lives and the device token the app signs in with (server.pair_claim).
public struct Credentials: Codable, Equatable, Sendable {
    public var server: URL
    public var token: String
    public var userName: String?

    public init(server: URL, token: String, userName: String? = nil) {
        self.server = server
        self.token = token
        self.userName = userName
    }

    /// The voice socket: wss when the server is https (the tailnet), ws on the LAN.
    public var voiceURL: URL? {
        guard var parts = URLComponents(url: server, resolvingAgainstBaseURL: false) else { return nil }
        parts.scheme = parts.scheme == "https" ? "wss" : "ws"
        parts.path = "/ws/voice"
        parts.queryItems = [URLQueryItem(name: "token", value: token)]
        return parts.url
    }
}

/// thursday://pair?server=https://...&code=...: what Settings > Devices opens on the phone.
public struct PairLink: Equatable, Sendable {
    public let server: URL
    public let code: String

    public init?(_ url: URL) {
        guard url.scheme == "thursday", url.host == "pair",
              let items = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems,
              let raw = items.first(where: { $0.name == "server" })?.value, let server = URL(string: raw),
              ["http", "https"].contains(server.scheme ?? ""), server.host != nil,
              let code = items.first(where: { $0.name == "code" })?.value, code.count >= 16
        else { return nil }
        self.server = server
        self.code = code
    }
}

public enum PairingError: Error, LocalizedError, Equatable {
    case refused(String)
    case unreachable(String)

    public var errorDescription: String? {
        switch self {
        case .refused(let why): return why
        case .unreachable(let why): return "Couldn't reach THURSDAY: \(why)"
        }
    }
}

public enum Pairing {
    /// The code from the link, traded for this phone's own device token.
    public static func claim(_ link: PairLink, deviceName: String = "iPhone app",
                             session: URLSession = .shared) async throws -> Credentials {
        var request = URLRequest(url: link.server.appending(path: "api/pair/claim"))
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONEncoder().encode(["code": link.code, "name": deviceName])
        request.timeoutInterval = 15
        let data: Data, response: URLResponse
        do {
            (data, response) = try await session.data(for: request)
        } catch {
            throw PairingError.unreachable(error.localizedDescription)
        }
        struct Claimed: Decodable { let token: String; let user: User?; struct User: Decodable { let name: String? } }
        struct Refused: Decodable { let detail: String }
        guard (response as? HTTPURLResponse)?.statusCode == 200 else {
            throw PairingError.refused((try? JSONDecoder().decode(Refused.self, from: data))?.detail ?? "Pairing failed.")
        }
        let got = try JSONDecoder().decode(Claimed.self, from: data)
        return Credentials(server: link.server, token: got.token, userName: got.user?.name)
    }
}

/// Where the credentials are kept: the Keychain on the phone, memory in checks.
public protocol CredentialStore: Sendable {
    func load() -> Credentials?
    func save(_ credentials: Credentials) throws
    func clear()
}

public final class MemoryCredentialStore: CredentialStore, @unchecked Sendable {
    private var value: Credentials?
    private let lock = NSLock()
    public init(_ value: Credentials? = nil) { self.value = value }
    public func load() -> Credentials? { lock.withLock { value } }
    public func save(_ credentials: Credentials) throws { lock.withLock { value = credentials } }
    public func clear() { lock.withLock { value = nil } }
}

#if canImport(Security)
/// The token in the Keychain, this device only, readable after the first unlock (so the app can reconnect in the
/// background with the screen locked).
public struct KeychainCredentialStore: CredentialStore {
    let service: String
    public init(service: String = "com.thursday.app.credentials") { self.service = service }

    private var query: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service,
         kSecAttrAccount as String: "owner"]
    }

    public func load() -> Credentials? {
        var q = query
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var out: CFTypeRef?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess, let data = out as? Data else { return nil }
        return try? JSONDecoder().decode(Credentials.self, from: data)
    }

    public func save(_ credentials: Credentials) throws {
        let data = try JSONEncoder().encode(credentials)
        SecItemDelete(query as CFDictionary)
        var add = query
        add[kSecValueData as String] = data
        add[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        let status = SecItemAdd(add as CFDictionary, nil)
        guard status == errSecSuccess else { throw PairingError.refused("Keychain error \(status)") }
    }

    public func clear() { SecItemDelete(query as CFDictionary) }
}
#endif
