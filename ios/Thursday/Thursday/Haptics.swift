import UIKit

/// The small taps he feels (2026-12-24): iOS's own, so they follow his system setting. The page says which and when
/// (TouchPage); "ready" as the finger lands, so the tap comes without the generator's warm-up.
@MainActor
final class Haptics {
    private let light = UIImpactFeedbackGenerator(style: .light)
    private let medium = UIImpactFeedbackGenerator(style: .medium)
    private let selection = UISelectionFeedbackGenerator()
    private let notice = UINotificationFeedbackGenerator()

    func ready(_ kind: String) { generator(kind)?.prepare() }

    func play(_ kind: String) {
        switch kind {
        case "light": light.impactOccurred()
        case "medium": medium.impactOccurred()
        case "selection": selection.selectionChanged()
        case "warning": notice.notificationOccurred(.warning)
        default: break
        }
    }

    private func generator(_ kind: String) -> UIFeedbackGenerator? {
        switch kind {
        case "light": return light
        case "medium": return medium
        case "selection": return selection
        default: return nil
        }
    }
}
