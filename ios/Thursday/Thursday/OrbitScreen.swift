import SwiftUI
import WebKit

/// Whether Orbit covers the page: from the moment she hears "Hey THURSDAY" with the app in front, until the conversation is
/// over, he taps, or the page has something to show (cooking, the stand, an alarm, the camera, an error). NativeVoice
/// says what she's doing; the page says when it needs the screen (WakePage).
@MainActor @Observable
final class Orbit {
    static let shared = Orbit()

    private(set) var showing = false
    private(set) var landing: CGRect?      // the page's planet: this one moves onto it before it goes
    private(set) var ground = Color("Ground")
    private(set) var ink = Color("Ink")
    private(set) var night = false
    var state = OrbitMotion.State.listening { didSet { if state != oldValue, showing { VoiceLog.write("orbit: \(state)") } } }

    @ObservationIgnored let motion = OrbitMotion()
    @ObservationIgnored let halo = OrbitHalo()
    @ObservationIgnored var sound: () -> (mic: Float, out: Float) = { (0, 0) }
    @ObservationIgnored weak var web: WKWebView?
    /// Has the page open voice mode, when the conversation began without it.
    @ObservationIgnored var join: () -> Void = {}
    @ObservationIgnored private var leaving: Task<Void, Never>?
    @ObservationIgnored let frames = Frames()

    func show() {
        leaving?.cancel(); leaving = nil
        landing = nil
        guard !showing else { return }
        frames.start()
        showing = true
        cover(true)
    }

    /// The conversation is over: it fades to whatever is under it.
    func hide() {
        guard showing else { return }
        leaving?.cancel(); leaving = nil
        gone("over")
    }

    /// He tapped, or the page needs the screen: her planet moves onto the page's, and the page has it from there.
    func reveal(_ why: String) {
        guard showing, leaving == nil else { return }
        join()
        cover(false)
        leaving = Task { [weak self] in
            for _ in 0..<12 {  // the page's voice screen may still be opening
                guard let self else { return }
                if let at = await self.pagePlanet() { self.landing = at; break }
                try? await Task.sleep(for: .milliseconds(60))
                if Task.isCancelled { return }
            }
            try? await Task.sleep(for: .milliseconds(self?.landing == nil ? 0 : 360))
            guard !Task.isCancelled, let self else { return }
            self.leaving = nil
            self.gone(why)
        }
    }

    private func gone(_ why: String) {
        cover(false)
        showing = false
        VoiceLog.write("orbit: \(why), \(frames.report)")
    }

    /// The page doesn't draw a planet nobody sees, and carries on from this one's place when it's back.
    private func cover(_ on: Bool) {
        web?.evaluateJavaScript("""
        typeof PARTICLES !== "undefined" && typeof orb !== "undefined" && (orb.covered = \(on)\(on ? "" : ", Object.assign(orb, \(motion.page))"))
        """, completionHandler: nil)
    }

    private func pagePlanet() async -> CGRect? {
        let found = try? await web?.evaluateJavaScript("""
        (() => {
          if (typeof V === "undefined" || !V.open || getComputedStyle(orb.cv).visibility !== "visible") return [];
          const r = orb.cv.getBoundingClientRect(), k = typeof ORB_W === "undefined" ? [4.6, 2.6] : [ORB_W, ORB_H], u = Math.min(r.width / k[0], r.height / k[1]);
          return u > 8 ? [r.x + r.width / 2, r.y + r.height / 2, u] : [];
        })()
        """)
        guard let n = found as? [Double], n.count == 3 else { return nil }
        return CGRect(x: n[0] - n[2], y: n[1] - n[2], width: n[2] * 2, height: n[2] * 2)
    }

    /// The page's own colours: its theme can differ from the phone's.
    func look(ground: String, ink: String, night: Bool) {
        if let c = Self.color(ground) { self.ground = c }
        if let c = Self.color(ink) { self.ink = c }
        self.night = night
    }

    private static func color(_ hex: String) -> Color? {
        guard hex.count == 7, hex.hasPrefix("#"), let n = UInt32(hex.dropFirst(), radix: 16) else { return nil }
        return Color(.sRGB, red: Double(n >> 16) / 255, green: Double(n >> 8 & 255) / 255, blue: Double(n & 255) / 255)
    }

    /// How smoothly it ran, for the log.
    final class Frames {
        private var count = 0, late = 0, first = 0.0, last = 0.0, work = 0.0
        func start() { count = 0; late = 0; first = 0; last = 0; work = 0 }
        func tick(_ time: Double) {
            if count == 0 { first = time } else if time - last > 0.03 { late += 1 }
            count += 1; last = time
        }
        func took(_ seconds: Double) { work += seconds }
        var report: String {
            guard count > 1, last > first else { return "no frames" }
            return String(format: "%.0f s, %.0f fps, %d late frames, %.2f ms each", last - first, Double(count - 1) / (last - first), late, work / Double(count) * 1000)
        }
    }
}

struct OrbitScreen: View {
    let orbit: Orbit
    @Environment(\.accessibilityReduceMotion) private var gentle
    @Environment(\.scenePhase) private var phase
    @State private var move = Move()

    /// From the middle of the screen onto the page's planet.
    private final class Move { var from: Double? }

    private var word: String {
        switch orbit.state {
        case .waiting: return ""
        case .listening: return "Listening"
        case .thinking: return "Thinking"
        case .speaking: return "Speaking"
        }
    }

    var body: some View {
        // Half the frames on Low Power Mode, none while the app isn't in front.
        let rate = ProcessInfo.processInfo.isLowPowerModeEnabled ? 30.0 : 60.0
        TimelineView(.animation(minimumInterval: 1 / rate, paused: phase == .background)) { line in
            Canvas(opaque: true, rendersAsynchronously: false) { context, size in
                let began = CACurrentMediaTime(), time = line.date.timeIntervalSinceReferenceDate, m = orbit.motion, sound = orbit.sound()
                orbit.frames.tick(time)
                m.step(to: time, state: orbit.state, sound: Double(orbit.state == .speaking ? sound.out : sound.mic), gentle: gentle)
                let all = CGRect(origin: .zero, size: size)
                context.fill(Path(all), with: .color(orbit.ground))
                if let picture = orbit.halo.image(size: size, glow: m.glow * (orbit.night ? 0.5 : 1), edge: m.edge) {
                    context.draw(Image(decorative: picture, scale: 1).interpolation(.high), in: all)
                }
                var at = CGPoint(x: size.width / 2, y: size.height * 0.46), unit = min(size.width / 5.2, size.height / 3.6)
                if let to = orbit.landing {
                    if move.from == nil { move.from = time }
                    let t = min(1, (time - move.from!) / 0.34), e = gentle ? 1 : 1 - pow(1 - t, 3)
                    at.x += (to.midX - at.x) * e; at.y += (to.midY - at.y) * e; unit += (to.width / 2 - unit) * e
                } else { move.from = nil }
                var planet = context
                if orbit.night { planet.opacity = 0.75 }
                m.draw(planet, center: at, unit: unit, state: orbit.state, ink: orbit.ink, gentle: gentle)
                orbit.frames.took(CACurrentMediaTime() - began)
            }
        }
        .overlay {
            GeometryReader { box in
                Text(word).font(.system(size: 17, weight: .medium)).foregroundStyle(orbit.ink.opacity(0.62))
                    .contentTransition(.opacity).animation(.easeOut(duration: 0.2), value: word)
                    .opacity(orbit.landing == nil ? 1 : 0)
                    .position(x: box.size.width / 2, y: box.size.height * 0.46 + min(box.size.width / 5.2, box.size.height / 3.6) * 2.3)
            }
        }
        .ignoresSafeArea()
        .contentShape(Rectangle())
        .onTapGesture { orbit.reveal("tapped") }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(word.isEmpty ? "THURSDAY" : "THURSDAY, \(word)")
        .accessibilityHint("Shows her words and the buttons")
        .accessibilityAddTraits(.isButton)
        .accessibilityAction { orbit.reveal("tapped") }
    }
}
