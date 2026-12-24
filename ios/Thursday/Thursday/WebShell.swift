import SwiftUI
import UIKit
import WebKit

/// His THURSDAY page in a WKWebView: the same page, design and code as Safari. Cookies persist (he logs in once),
/// the mic and camera are granted to the app instead of asked per visit, media plays inline without a tap, links to
/// other sites open in Safari, and a crashed page reloads itself.
struct WebShell: UIViewRepresentable {
    let url: URL
    var token: String = ""

    func makeCoordinator() -> Coordinator { Coordinator(home: url, token: token) }

    func makeUIView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.allowsInlineMediaPlayback = true
        config.mediaTypesRequiringUserActionForPlayback = []
        config.websiteDataStore = .default()
        config.applicationNameForUserAgent = "ThursdayApp/1"
        config.userContentController.add(context.coordinator.voice, name: "thursday")  // voice mode runs native
        let web = WKWebView(frame: .zero, configuration: config)
        context.coordinator.voice.web = web
        context.coordinator.attach(web)
        web.uiDelegate = context.coordinator
        web.navigationDelegate = context.coordinator
        web.isOpaque = false
        web.backgroundColor = UIColor(named: "Ground")
        web.scrollView.contentInsetAdjustmentBehavior = .never
        web.scrollView.bounces = false
        web.isInspectable = true  // Safari → Develop → this iPhone, for debugging
        web.load(URLRequest(url: url))
        return web
    }

    func updateUIView(_ web: WKWebView, context: Context) {}

    @MainActor
    final class Coordinator: NSObject, WKUIDelegate, WKNavigationDelegate {
        let home: URL
        let voice: NativeVoice

        private weak var web: WKWebView?
        private var loaded = false

        init(home: URL, token: String) {
            self.home = home
            voice = NativeVoice(server: home, token: token)
            super.init()
            NotificationCenter.default.addObserver(forName: VoiceLink.note, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.openVoiceLink() }
            }
        }

        func attach(_ web: WKWebView) { self.web = web }

        /// A widget's tap: the page opens voice mode on its hash (as /#voice and /#stand do in Safari).
        private func openVoiceLink() {
            guard loaded, let web, let hash = VoiceLink.pending else { return }
            VoiceLink.pending = nil
            web.evaluateJavaScript("location.hash = '\(hash)'")
        }

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            loaded = true
            openVoiceLink()
            Task { await voice.shareWithWidgets() }  // the login now known (a cookie appears once he logs in)
        }

        // The app has the permission (iOS asked once); the page never asks again.
        func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin,
                     initiatedByFrame frame: WKFrameInfo, type: WKMediaCaptureType,
                     decisionHandler: @escaping @MainActor (WKPermissionDecision) -> Void) {
            decisionHandler(origin.host == home.host ? .grant : .deny)
        }

        // His THURSDAY stays in the app; anything else (a link in a reply, a thursday:// pairing link) goes out.
        func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                     decisionHandler: @escaping @MainActor (WKNavigationActionPolicy) -> Void) {
            guard let target = action.request.url else { return decisionHandler(.cancel) }
            let ours = target.host == home.host && ["http", "https"].contains(target.scheme ?? "")
            if ours || target.scheme == "about" || target.scheme == "blob" || target.scheme == "data" {
                return decisionHandler(.allow)
            }
            UIApplication.shared.open(target)
            decisionHandler(.cancel)
        }

        // A window.open (her links): Safari.
        func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                     for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
            if let target = action.request.url { UIApplication.shared.open(target) }
            return nil
        }

        func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
            webView.reload()  // iOS reclaimed the page's process (memory): come straight back
        }

        // alert() and confirm() as native alerts (a bare web view drops them; confirm would read as "no").
        func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                     initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping @MainActor () -> Void) {
            present(message, cancel: nil) { _ in completionHandler() }
        }

        func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                     initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping @MainActor (Bool) -> Void) {
            present(message, cancel: "Cancel") { completionHandler($0) }
        }

        private func present(_ message: String, cancel: String?, done: @escaping @MainActor (Bool) -> Void) {
            let alert = UIAlertController(title: nil, message: message, preferredStyle: .alert)
            if let cancel { alert.addAction(UIAlertAction(title: cancel, style: .cancel) { _ in done(false) }) }
            alert.addAction(UIAlertAction(title: "OK", style: .default) { _ in done(true) })
            let root = UIApplication.shared.connectedScenes.compactMap { ($0 as? UIWindowScene)?.keyWindow }.first?.rootViewController
            guard let root else { return done(false) }
            (root.presentedViewController ?? root).present(alert, animated: true)
        }
    }
}
