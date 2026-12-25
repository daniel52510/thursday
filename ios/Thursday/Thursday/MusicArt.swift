import CryptoKit
import UIKit

/// The song's cover for the lock-screen card (2026-12-24). A Live Activity can't load a picture itself, so the app makes
/// it small and leaves it in the app group (WidgetLink.artFile), named by its address. Only the current one is kept.
@MainActor
final class MusicArt {
    private var address = "", name = ""
    private var wanted = ""
    private var failed = (address: "", at: Date.distantPast)

    /// The cover's file for this address: at once if it's here, nil if it has to be fetched first.
    func ready(_ address: String) -> String? {
        wanted = address
        if address.isEmpty { return "" }
        return address == self.address ? name : nil
    }

    /// Its file once it's here; empty if it can't be had, or he's on another song by then.
    func fetch(_ address: String) async -> String {
        guard failed.address != address || -failed.at.timeIntervalSinceNow > 60, let url = URL(string: address), url.scheme == "https" else { return "" }
        let request = URLRequest(url: url, timeoutInterval: 8)
        guard let (data, response) = try? await URLSession.shared.data(for: request),
              (response as? HTTPURLResponse)?.statusCode == 200, let small = await Self.small(data) else {
            failed = (address, Date())
            return ""
        }
        guard wanted == address else { return "" }
        let file = "art-" + SHA256.hash(data: Data(address.utf8)).prefix(8).map { String(format: "%02x", $0) }.joined() + ".jpg"
        guard let target = WidgetLink.artFile(file) else { return "" }
        do { try small.write(to: target, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication]) } catch { return "" }
        (self.address, name) = (address, file)
        Task {  // the card may still be drawing the last song
            try? await Task.sleep(for: .seconds(5))
            let folder = target.deletingLastPathComponent()
            for old in (try? FileManager.default.contentsOfDirectory(atPath: folder.path)) ?? []
            where old.hasPrefix("art-") && old.hasSuffix(".jpg") && old != self.name {
                try? FileManager.default.removeItem(at: folder.appending(path: old))
            }
        }
        return file
    }

    /// The middle square, 120 px: YouTube's covers can be wide, and a widget has little memory.
    nonisolated private static func small(_ data: Data) async -> Data? {
        guard let image = UIImage(data: data), image.size.width > 0, image.size.height > 0 else { return nil }
        let side = 120.0, scale = side / min(image.size.width, image.size.height)
        let size = CGSize(width: image.size.width * scale, height: image.size.height * scale)
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        format.opaque = true
        return UIGraphicsImageRenderer(size: .init(width: side, height: side), format: format).jpegData(withCompressionQuality: 0.85) { _ in
            image.draw(in: .init(x: (side - size.width) / 2, y: (side - size.height) / 2, width: size.width, height: size.height))
        }
    }
}
