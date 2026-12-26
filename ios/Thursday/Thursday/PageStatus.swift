import Network
import SwiftUI
import WebKit

/// Whether his page is up (2026-12-24). Before this, a page that couldn't load left the app empty: no word, no retry.
/// Now a load that fails, hangs or comes back broken says so (ConnectView), and is tried again by itself: after a few
/// seconds, when the network changes, and when the app comes to the front.
@MainActor @Observable
final class PageStatus {
    enum Phase: String {
        case connecting   // the first load, nothing wrong yet
        case ready
        case unreachable  // the Mac didn't answer
        case incomplete   // the Mac answered, but the page's outside files (cdnjs) didn't arrive
    }

    private(set) var phase = Phase.connecting
    private(set) var trying = false
    private(set) var offline = false
    let home: URL

    @ObservationIgnored weak var web: WKWebView?
    @ObservationIgnored var isActive: () -> Bool = { true }
    @ObservationIgnored var log: (String) -> Void = { _ in }
    @ObservationIgnored private let patience: Double      // how long a load may take before it counts as stuck
    @ObservationIgnored private let waits: [Double]       // between tries, the last one repeated
    @ObservationIgnored private var failures = 0
    @ObservationIgnored private var committed = false
    @ObservationIgnored private var watchdog: Task<Void, Never>?
    @ObservationIgnored private var retry: Task<Void, Never>?
    @ObservationIgnored private let network = NWPathMonitor()

    init(home: URL, patience: Double = 12, waits: [Double] = [2, 4, 6, 10]) {
        self.home = home
        self.patience = patience
        self.waits = waits
        network.pathUpdateHandler = { [weak self] path in
            let up = path.status == .satisfied
            Task { @MainActor in self?.networkChanged(up: up) }
        }
        network.start(queue: .main)
    }

    deinit { network.cancel() }

    /// Runs in the page once it's built. The libraries it can't do without come from outside; without them it's a shell
    /// that does nothing.
    static let script = """
    window.webkit.messageHandlers.thursday.postMessage({ cmd: "page-built",
      ok: typeof marked !== "undefined" && typeof DOMPurify !== "undefined" });
    """

    func load() {
        retry?.cancel()
        trying = true
        // Always asks whether the page has changed. Left to itself iOS reused its copy for a tenth of the page's age without
        // asking, so a new version didn't show until a later launch (DJ mode, 2026-12-26).
        // (The header, not reloadRevalidatingCacheData: that one fetches the whole page again even when it's the same.)
        var request = URLRequest(url: home, timeoutInterval: patience)
        request.setValue("no-cache", forHTTPHeaderField: "Cache-Control")
        web?.load(request)
    }

    /// Try now, or the app came to the front: only when something's wrong and no try is running.
    func retryNow() {
        guard phase == .unreachable || phase == .incomplete, !trying else { return }
        load()
    }

    // ---- what the web view says ----

    func started() {
        committed = false
        trying = true
        watchdog?.cancel()
        watchdog = Task { [weak self, patience] in
            try? await Task.sleep(for: .seconds(patience))
            guard !Task.isCancelled, let self else { return }
            self.stuck()
        }
    }

    func arrived() { committed = true }

    func built(ok: Bool) {
        guard ok else { return problem(.incomplete, "built without its outside files") }
        watchdog?.cancel()
        retry?.cancel()
        if phase != .ready { log("page: up after \(failures) failed tries") }
        failures = 0
        trying = false
        phase = .ready
    }

    func failed(_ error: Error) {
        let e = error as NSError
        // Overtaken by another load, or a link that opened elsewhere: not a failure.
        if e.domain == NSURLErrorDomain && e.code == NSURLErrorCancelled { return }
        if e.domain == "WebKitErrorDomain" && e.code == 102 { return }
        problem(.unreachable, "\(e.domain) \(e.code)")
    }

    /// An answer from what stands in front of THURSDAY (a proxy) while THURSDAY itself is down.
    func badAnswer(_ status: Int) { problem(.unreachable, "HTTP \(status)") }

    private func stuck() {
        if committed {
            // Still loading: say so, and let it finish (built clears this).
            log("page: stuck on its outside files")
            trying = false
            phase = .incomplete
            plan(after: 20)
        } else {
            web?.stopLoading()
            problem(.unreachable, "no answer in \(Int(patience)) s")
        }
    }

    private func problem(_ next: Phase, _ why: String) {
        watchdog?.cancel()
        trying = false
        if failures == 0 || phase != next { log("page: \(next.rawValue), \(why)") }
        phase = next
        failures += 1
        plan(after: waits[min(failures, waits.count) - 1])
    }

    private func plan(after seconds: Double) {
        retry?.cancel()
        retry = Task { [weak self] in
            try? await Task.sleep(for: .seconds(seconds))
            guard !Task.isCancelled, let self, self.isActive() else { return }  // in the background: when he's back
            self.retryNow()
        }
    }

    private func networkChanged(up: Bool) {
        let back = offline && up
        offline = !up
        if back { retryNow() }
    }
}

/// Over the page until it's up: the mark while it connects, then what's wrong and what he can do about it.
struct ConnectView: View {
    let status: PageStatus

    private var words: (title: String, text: String) {
        if status.phase == .incomplete {
            return ("THURSDAY can’t finish opening",
                    "Your Mac answered, but a few files the page needs from the internet haven’t loaded. It keeps trying by itself.")
        }
        if status.offline {
            return ("This iPhone is offline", "Turn on Wi-Fi or cellular. THURSDAY opens by itself once you’re back.")
        }
        return ("Can’t reach your Mac",
                "Make sure it’s awake, and that this iPhone is on your home Wi-Fi or Tailscale. THURSDAY opens by itself once it answers.")
    }

    var body: some View {
        GeometryReader { room in
            ScrollView {
                VStack(spacing: 0) {
                    Image("Mark")
                        .resizable()
                        .frame(width: 88, height: 88)
                        .clipShape(RoundedRectangle(cornerRadius: 20, style: .continuous))
                        .accessibilityHidden(true)
                    if status.phase != .connecting {
                        VStack(spacing: 12) {
                            Text(words.title)
                                .font(.title2.weight(.semibold))
                                .accessibilityAddTraits(.isHeader)
                            Text(words.text)
                                .font(.body)
                                .foregroundStyle(Color("Ink").opacity(0.7))
                            Text(status.home.host ?? "")
                                .font(.footnote.monospaced())
                                .foregroundStyle(Color("Ink").opacity(0.6))
                                .padding(.top, 4)
                            Button { status.retryNow() } label: {
                                ZStack {
                                    Text("Try now").opacity(status.trying ? 0 : 1)
                                    if status.trying { ProgressView().tint(Color("Ground")) }
                                }
                                .font(.body.weight(.semibold))
                                .foregroundStyle(Color("Ground"))
                                .frame(minWidth: 140, minHeight: 50)
                                .background(Capsule().fill(Color("Ink")))
                            }
                            .buttonStyle(.plain)
                            .disabled(status.trying)
                            .accessibilityLabel(status.trying ? "Trying" : "Try now")
                            .padding(.top, 16)
                        }
                        .multilineTextAlignment(.center)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.top, 28)
                        .transition(.opacity)
                    }
                }
                .frame(maxWidth: 340)
                .padding(24)
                .frame(maxWidth: .infinity, minHeight: room.size.height)
            }
        }
        .foregroundStyle(Color("Ink"))
        .background(Color("Ground").ignoresSafeArea())
        .animation(.easeOut(duration: 0.25), value: status.phase)
    }
}
