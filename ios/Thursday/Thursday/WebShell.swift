import SwiftUI
import UIKit
import WebKit

/// His THURSDAY page in a WKWebView: the same page, design and code as Safari. Cookies persist (he logs in once),
/// the mic and camera are granted to the app instead of asked per visit, media plays inline without a tap, links to
/// other sites open in Safari, and a crashed page reloads itself. PageStatus follows whether it's up.
struct WebShell: UIViewRepresentable {
    let url: URL
    var token: String = ""
    let status: PageStatus

    func makeCoordinator() -> Coordinator { Coordinator(home: url, token: token, status: status) }

    func makeUIView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.allowsInlineMediaPlayback = true
        config.mediaTypesRequiringUserActionForPlayback = []
        config.websiteDataStore = .default()
        config.applicationNameForUserAgent = "ThursdayApp/1"
        config.userContentController.add(context.coordinator.voice, name: "thursday")  // voice mode runs native
        for source in [PageStatus.script, PageFixes.script, ChatPage.script, MusicPage.script, TouchPage.script, VoicePage.script, StandPage.script, WakePage.script,
                       MusicSettings.script] {
            config.userContentController.addUserScript(
                WKUserScript(source: source, injectionTime: .atDocumentEnd, forMainFrameOnly: true))
        }
        let web = WKWebView(frame: .zero, configuration: config)
        context.coordinator.voice.web = web
        context.coordinator.voice.volume.attach(to: web)
        context.coordinator.attach(web)
        web.uiDelegate = context.coordinator
        web.navigationDelegate = context.coordinator
        web.isOpaque = false
        web.backgroundColor = UIColor(named: "Ground")
        web.scrollView.contentInsetAdjustmentBehavior = .never
        web.scrollView.bounces = false
        web.isInspectable = true  // Safari → Develop → this iPhone, for debugging
        status.web = web
        status.load()
        return web
    }

    func updateUIView(_ web: WKWebView, context: Context) {}

    @MainActor
    final class Coordinator: NSObject, WKUIDelegate, WKNavigationDelegate {
        let home: URL
        let voice: NativeVoice
        private let status: PageStatus
        private let uploads = UploadViewer()

        private weak var web: WKWebView?
        private var loaded = false
        private var charger: OnCharger?

        init(home: URL, token: String, status: PageStatus) {
            self.home = home
            self.status = status
            voice = NativeVoice.shared(server: home, token: token)
            super.init()
            voice.onPageBuilt = { [weak status] ok in status?.built(ok: ok) }
            status.log = { VoiceLog.write($0) }
            status.isActive = { UIApplication.shared.applicationState == .active }
            NotificationCenter.default.addObserver(forName: UIApplication.didBecomeActiveNotification, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.status.retryNow() }
            }
            NotificationCenter.default.addObserver(forName: VoiceLink.note, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.openVoiceLink() }
            }
        }

        func attach(_ web: WKWebView) {
            self.web = web
            charger = OnCharger(voice: voice, web: web)
        }

        /// A widget's tap: the page opens voice mode on its hash (as /#voice and /#stand do in Safari).
        private func openVoiceLink() {
            guard loaded, let web, let hash = VoiceLink.take() else { return }
            // Already in voice mode and quiet: the same as a tap on the mic, so she listens again.
            web.evaluateJavaScript("""
            if ('\(hash)' === '#voice' && V.open && (V.state === 'idle' || V.state === 'wake')) $('voiceOrbBtn').click();
            else location.hash = '\(hash)';
            """, completionHandler: nil)
        }

        func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
            loaded = false  // a widget's link waits for the new page
            status.started()
        }

        func webView(_ webView: WKWebView, didCommit navigation: WKNavigation!) { status.arrived() }

        func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
            failed(error)
        }

        func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) { failed(error) }

        private func failed(_ error: Error) {
            status.failed(error)
            loaded = status.phase == .ready  // only cancelled: the page he had is still there
        }

        // THURSDAY down behind something that still answers (a proxy's 502): not a page to show him.
        func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
                     decisionHandler: @escaping @MainActor (WKNavigationResponsePolicy) -> Void) {
            if response.isForMainFrame, let code = (response.response as? HTTPURLResponse)?.statusCode, code >= 500 {
                decisionHandler(.cancel)
                status.badAnswer(code)
            } else {
                decisionHandler(.allow)
            }
        }

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            loaded = true
            openVoiceLink()
            voice.pageLoaded()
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

        // A window.open: his own photos and documents open here, her links in Safari.
        func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                     for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
            guard let target = action.request.url else { return nil }
            if UploadViewer.handles(target, home: home) {
                Task {
                    var request = URLRequest(url: target)
                    await voice.authorize(&request)
                    guard let root = webView.window?.rootViewController, await !uploads.open(request, over: root) else { return }
                    present("Couldn’t open this file. Your Mac may not be reachable.", cancel: nil) { _ in }
                }
            } else {
                UIApplication.shared.open(target)
            }
            return nil
        }

        func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
            status.load()  // iOS reclaimed the page's process (memory): come straight back (reload() does nothing if it never loaded)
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
