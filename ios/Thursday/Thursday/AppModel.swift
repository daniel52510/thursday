import Foundation
import Observation
import ThursdayKit

/// Which THURSDAY this phone talks to. A pairing link (Settings → Devices → Pair the iPhone app) gives the server and
/// this phone's own device token, kept in the Keychain; typing the address works too (then he logs in on the page).
@Observable @MainActor
final class AppModel {
    private let store = KeychainCredentialStore()
    var credentials: Credentials?
    var pairing = false
    var error: String?

    init() {
        credentials = store.load()
    }

    /// thursday://pair?server=…&code=… (from the Settings button, or a tap on the link).
    func open(_ url: URL) {
        guard let link = PairLink(url) else { return }
        pairing = true
        error = nil
        Task {
            do {
                let paired = try await Pairing.claim(link, deviceName: "THURSDAY app")
                try store.save(paired)
                credentials = paired
            } catch {
                self.error = error.localizedDescription
            }
            pairing = false
        }
    }

    /// His THURSDAY's address, typed: the page asks him to log in once, then the app remembers him.
    func use(address: String) {
        var text = address.trimmingCharacters(in: .whitespacesAndNewlines)
        if !text.contains("://") { text = "https://" + text }
        guard let url = URL(string: text), let scheme = url.scheme, ["http", "https"].contains(scheme), url.host != nil else {
            error = "That doesn't look like an address. It's what you open THURSDAY with in Safari."
            return
        }
        let manual = Credentials(server: url, token: "")
        try? store.save(manual)
        credentials = manual
        error = nil
    }

    func forget() {
        store.clear()
        credentials = nil
    }
}
