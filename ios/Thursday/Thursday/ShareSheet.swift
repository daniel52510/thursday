import UIKit

/// iOS's share sheet for one of her replies (2026-12-24): Messages, Notes, Mail, whatever he has.
@MainActor
enum ShareSheet {
    static func show(_ text: String, over root: UIViewController?) {
        guard !text.isEmpty, let root else { return }
        let top = root.presentedViewController ?? root
        guard !(top is UIActivityViewController) else { return }  // a second tap while it opens
        top.present(UIActivityViewController(activityItems: [text], applicationActivities: nil), animated: true)
    }
}
