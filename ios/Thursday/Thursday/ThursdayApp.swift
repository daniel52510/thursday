// THURSDAY for iPhone, phase 1: his THURSDAY page, full screen, looking exactly as it does in Safari, in a shell that
// fixes what Safari can't: the mic and camera are granted to the app once (not asked again on every visit), audio
// keeps going when the app is in the background (UIBackgroundModes audio), and a pairing link (thursday://pair) opens
// here. Native voice, the on-phone wake word, StandBy and widgets come in phase 2 (ThursdayKit has the groundwork).
import ActivityKit
import AVFoundation
import SwiftUI
import ThursdayKit

@main
struct ThursdayApp: App {
    @State private var model = AppModel()

    init() {
        VoiceLog.write("app: launched, build \(Bundle.main.infoDictionary?["CFBundleVersion"] as? String ?? "?")")
        VoiceIntents.openVoice = { VoiceLink.open($0) }  // Siri, Shortcuts, the control
        VoiceIntents.startListening = { try await NativeVoice.startListening() }
        // A Live Activity left from before (a reinstall, a crash) keeps showing its old snapshot: end them all at launch;
        // voice mode starts a fresh one.
        let left = Activity<ThursdayActivity>.activities  // now: a Shortcut that starts listening shows its own in a moment
        Task {
            for old in left { await old.end(nil, dismissalPolicy: .immediate) }
        }
    }

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(model)
                // Plain playback until voice mode opens (VoiceAudio switches to recording then, and back after): music keeps
                // going in the background and through the silent switch, and goes to AirPods in full quality the moment
                // they're in (recording without letting them be a headset sent everything to the speaker, 2026-12-24).
                // Not in init: "pause THURSDAY" to Siri can start the app unseen, and it would stop another app's sound.
                .onAppear { if !NativeVoice.hasAudio { VoiceAudio.playbackOnly() } }  // not from under "Hey THURSDAY"
                .onOpenURL { url in
                    // A widget: thursday://voice or thursday://stand opens voice mode (the page's own #voice / #stand).
                    if let host = url.host, ["voice", "stand"].contains(host) { VoiceLink.open("#" + host) }
                    else { model.open(url) }
                }
        }
    }
}

struct RootView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        if let credentials = model.credentials {
            PageView(credentials: credentials)
        } else {
            PairView()
        }
    }
}

/// The page, and over it the connecting and can't-reach-your-Mac screen until it's up.
struct PageView: View {
    let credentials: Credentials
    @State private var status: PageStatus

    init(credentials: Credentials) {
        self.credentials = credentials
        _status = State(initialValue: PageStatus(home: credentials.server))
    }

    var body: some View {
        ZStack {
            WebShell(url: credentials.server, token: credentials.token, status: status)
                .ignoresSafeArea()  // the page pads itself for the notch and home bar (viewport-fit=cover)
                .background(Color("Ground"))
                .accessibilityHidden(status.phase != .ready)
            if status.phase != .ready { ConnectView(status: status).transition(.opacity) }
            if Orbit.shared.showing { OrbitScreen(orbit: .shared).transition(.opacity) }  // she heard "Hey THURSDAY"
        }
        .animation(.easeOut(duration: 0.25), value: status.phase == .ready)
        .animation(.easeOut(duration: 0.22), value: Orbit.shared.showing)
    }
}

/// A voice link from a widget, for the page: given now if it's loaded, else when it finishes loading.
@MainActor
enum VoiceLink {
    static let note = Notification.Name("thursdayVoiceLink")
    private static var asked: (hash: String, at: Date)?

    /// Given once, and only while he'd still expect it: not minutes later, when the Mac can be reached again.
    static func take() -> String? {
        defer { asked = nil }
        guard let asked, -asked.at.timeIntervalSinceNow < 60 else { return nil }
        return asked.hash
    }

    static func open(_ hash: String) {
        VoiceLog.write("link: \(hash)")
        asked = (hash, Date())
        NotificationCenter.default.post(name: note, object: nil)
    }
}
