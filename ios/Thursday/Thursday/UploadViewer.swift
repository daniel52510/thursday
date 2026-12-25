import QuickLook
import UIKit

/// A photo or document from a chat, opened here (2026-12-24): it opened in Safari, which isn't signed in to THURSDAY.
/// The file is fetched with the app's own login, shown in iOS's viewer (zoom, share, pages), and deleted after.
@MainActor
final class UploadViewer: NSObject, QLPreviewControllerDataSource, @preconcurrency QLPreviewControllerDelegate {
    private var file: URL?
    private var busy = false

    static func handles(_ url: URL, home: URL) -> Bool {
        url.host == home.host && url.port == home.port && url.path.hasPrefix("/api/upload/")
    }

    /// False when it couldn't be fetched or shown.
    func open(_ request: URLRequest, over root: UIViewController) async -> Bool {
        guard !busy, file == nil else { return true }  // a second tap while it opens
        busy = true
        defer { busy = false }
        let answer = try? await URLSession.shared.data(for: request)
        let code = (answer?.1 as? HTTPURLResponse)?.statusCode
        VoiceLog.write("file: \(code.map { "answer \($0)" } ?? "no answer")")
        guard let (data, response) = answer, code == 200 else { return false }
        let name = ((response.suggestedFilename ?? "file") as NSString).lastPathComponent
        let folder = FileManager.default.temporaryDirectory.appending(path: "upload-\(UUID().uuidString)")
        let target = folder.appending(path: name)
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            try data.write(to: target, options: .completeFileProtection)
        } catch { return false }
        file = target
        let viewer = QLPreviewController()
        viewer.dataSource = self
        viewer.delegate = self
        (root.presentedViewController ?? root).present(viewer, animated: true)
        return true
    }

    func numberOfPreviewItems(in controller: QLPreviewController) -> Int { file == nil ? 0 : 1 }

    func previewController(_ controller: QLPreviewController, previewItemAt index: Int) -> QLPreviewItem {
        (file ?? URL(fileURLWithPath: "/")) as NSURL
    }

    func previewControllerDidDismiss(_ controller: QLPreviewController) {
        if let file { try? FileManager.default.removeItem(at: file.deletingLastPathComponent()) }
        file = nil
    }
}
