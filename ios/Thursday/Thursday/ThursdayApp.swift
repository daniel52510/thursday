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
        // Plain playback until voice mode opens (VoiceAudio switches to recording then, and back after): music keeps
        // going in the background and through the silent switch, and goes to AirPods in full quality the moment
        // they're in (recording without letting them be a headset sent everything to the speaker, 2026-12-24).
        VoiceAudio.playbackOnly()
        // A Live Activity left from before (a reinstall, a crash) keeps showing its old snapshot: end them all at launch;
        // voice mode starts a fresh one.
        Task {
            for old in Activity<ThursdayActivity>.activities { await old.end(nil, dismissalPolicy: .immediate) }
        }
    }

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(model)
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
            WebShell(url: credentials.server, token: credentials.token)
                .ignoresSafeArea()  // the page pads itself for the notch and home bar (viewport-fit=cover)
                .background(Color("Ground"))
        } else {
            PairView()
        }
    }
}

/// A voice link from a widget, for the page: given now if it's loaded, else when it finishes loading.
@MainActor
enum VoiceLink {
    static let note = Notification.Name("thursdayVoiceLink")
    static var pending: String?

    static func open(_ hash: String) {
        pending = hash
        NotificationCenter.default.post(name: note, object: nil)
    }
}
