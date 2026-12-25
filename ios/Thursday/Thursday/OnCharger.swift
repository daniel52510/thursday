import CoreMotion
import UIKit
import WebKit

/// THURSDAY's stand in place of Apple's StandBy (2026-12-25). iOS shows StandBy on a phone that's locked, charging and
/// on its side, and no app can replace it there. So the phone doesn't lock: while the stand is on the charger the screen
/// stays on, and with the app open, putting the phone on a charger sideways opens the stand by itself (StandWatch).
/// Off the charger a resting stand lets the phone lock as usual, and the lock-screen card takes over.
@MainActor
final class OnCharger {
    private let voice: NativeVoice
    private weak var web: WKWebView?
    private let motion = CMMotionManager()
    private var watch = StandWatch()
    private var timer: Timer?
    private var turned = false     // this side turned the screen (rotation lock), so it turns it back
    private var wanted = false     // on the stand, and the page hasn't taken it yet (still loading, or he's typing)

    private var charging: Bool { [.charging, .full].contains(UIDevice.current.batteryState) }

    init(voice: NativeVoice, web: WKWebView) {
        self.voice = voice
        self.web = web
        UIDevice.current.isBatteryMonitoringEnabled = true
        voice.onStateChange = { [weak self] in self?.stayAwake() }
        for name in [UIDevice.batteryStateDidChangeNotification, UIApplication.didBecomeActiveNotification, UIApplication.willResignActiveNotification] {
            NotificationCenter.default.addObserver(forName: name, object: nil, queue: .main) { [weak self] note in
                let leaving = note.name == UIApplication.willResignActiveNotification
                MainActor.assumeIsolated { self?.update(active: !leaving) }
            }
        }
        update(active: UIApplication.shared.applicationState == .active)
    }

    /// The motion sensor only runs while the app is in front and there's a reason to look: charging, or just unplugged.
    private func update(active: Bool) {
        stayAwake()
        let look = active && (charging || watch.there)
        guard look != (timer != nil) else { return }
        if look {
            if motion.isAccelerometerAvailable { motion.accelerometerUpdateInterval = 0.5; motion.startAccelerometerUpdates() }
            timer = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { [weak self] _ in
                MainActor.assumeIsolated { self?.look() }
            }
        } else {
            timer?.invalidate(); timer = nil
            motion.stopAccelerometerUpdates()
        }
    }

    private func look() {
        guard let g = motion.accelerometerData?.acceleration else { return }
        switch watch.step(charging: charging, x: g.x, z: g.z) {
        case .arrived:
            VoiceLog.write("stand: charging and sideways")
            wanted = true
        case .left:
            VoiceLog.write("stand: \(charging ? "picked up" : "off the charger")")
            wanted = false
            if turned { turned = false; turn(.portrait) }
            if !charging { update(active: true) }
        case .nothing: break
        }
        if wanted { openStand(right: g.x < 0) }
    }

    /// The page decides: not over an open window or while he's typing (asked again in half a second).
    private func openStand(right: Bool) {
        web?.evaluateJavaScript("""
        (() => {
          if (typeof V === "undefined" || typeof openVoiceLink !== "function" || !ME) return "wait";
          if (V.open) return V.stand ? "already" : "talking";
          if (document.querySelector("dialog[open]") || document.activeElement?.matches("input, textarea")) return "wait";
          location.hash = "#stand"; return "opened";
        })()
        """) { [weak self] answer, _ in
            MainActor.assumeIsolated {
                guard let self, self.wanted, let answer = answer as? String, answer != "wait" else { return }
                self.wanted = false
                VoiceLog.write("stand: \(answer)")
                if answer != "talking", let web = self.web, web.bounds.width < web.bounds.height {  // rotation lock is on
                    self.turned = true
                    self.turn(right ? .landscapeRight : .landscapeLeft)
                }
            }
        }
    }

    private func turn(_ way: UIInterfaceOrientationMask) {
        web?.window?.windowScene?.requestGeometryUpdate(.iOS(interfaceOrientations: way)) { error in
            VoiceLog.write("stand: the screen didn't turn: \((error as NSError).code)")
        }
    }

    /// The page asks for this too (its wake lock), but an app's page can't be sure to get it.
    private func stayAwake() {
        let awake = voice.isOpen && (charging || !voice.resting)
        guard UIApplication.shared.isIdleTimerDisabled != awake else { return }
        UIApplication.shared.isIdleTimerDisabled = awake
        VoiceLog.write("screen: \(awake ? "stays on" : "may lock")")
    }
}
