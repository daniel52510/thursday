import SwiftUI

/// Orbit (2026-12-25): her planet, its ring of particles and the halo round the screen's edge. The same drawing as
/// drawOrb and drawHalo in static/index.html, number for number, so that one can take over from the other: change both.
/// This file is the motion; OrbitScreen.swift is when it shows.
final class OrbitMotion {
    enum State: String { case waiting, listening, thinking, speaking }

    struct Particle { let a, r, s: Double; let c: Int; let ph: Double }
    struct Wave { let at, a: Double }

    static let particles: [Particle] = {
        var seed = 7  // the page's generator: the same 220 there
        func rnd() -> Double { seed = seed * 48271 % 2147483647; return Double(seed) / 2147483647 }
        return (0..<220).map { i in
            let a = Double(i) / 220 * 2 * .pi + rnd() * 0.03, r = 0.92 + rnd() * 0.16, s = 0.6 + rnd() * 1.4
            return Particle(a: a, r: r, s: s, c: i % 5, ph: rnd() * 6.28)
        }
    }()

    private(set) var level = 0.0, clock = 0.0, phase = 0.0, swirl = 0.0, spin = 0.0, moon = 0.0
    private(set) var turn = 0.0, run = 0.0, edge = 0.0, energy = 0.12, glow = 0.0, chase = 0.0
    private(set) var waves: [Wave] = []
    private var speed = (ripple: 0.4, clouds: 0.12, moon: 0.0, turn: 0.05)
    private var last: Double?

    /// `sound` is 0 to 1 as VoiceAudio measures it: his voice while listening, hers while speaking.
    func step(to time: Double, state: State, sound: Double, gentle: Bool) {
        let dt = min(0.05, max(0, time - (last ?? time)))
        last = time
        func ease(_ tau: Double) -> Double { 1 - exp(-dt / tau) }
        let loud = max(0, (sound - 0.2) / 0.8) * 0.76  // the hiss of a quiet room is silence (the page's levelBands)
        let target = min(1, loud * (state == .speaking ? 2.2 : state == .listening ? 1.8 : 0))
        level += (target - level) * ease(target > level ? 0.06 : 0.25)
        let L = level
        var want: (ripple: Double, clouds: Double, moon: Double, turn: Double, energy: Double, glow: Double, chase: Double)
        switch state {
        case .thinking: want = (1.6, 0.9, 1.8, 0.9, 0.6, 0.3, 1)
        case .speaking: want = (0.9 + L * 0.8, 0.35 + L * 0.4, 1, 0.14, 0.75, 0.3 + L * 0.3, 0)
        case .listening: want = (0.6 + L * 0.6, 0.25 + L * 0.3, 0, 0.1, 0.65, 0.24 + L * 0.55, 0)
        case .waiting: want = (0.4, 0.12, 0, 0.05, 0.2, 0.1 + 0.03 * sin(clock * 1.2), 0)
        }
        if gentle { want.ripple = 0.3; want.clouds = 0.08; want.moon = 0; want.turn = 0.02; want.chase = 0 }
        speed.ripple += (want.ripple - speed.ripple) * ease(0.6)
        speed.clouds += (want.clouds - speed.clouds) * ease(0.6)
        speed.moon += (want.moon - speed.moon) * ease(0.6)
        speed.turn += (want.turn - speed.turn) * ease(0.6)
        energy += (want.energy - energy) * ease(0.4)
        chase += (want.chase - chase) * ease(0.3)
        glow += (want.glow - glow) * ease(want.glow > glow ? 0.09 : 0.3)
        clock += dt
        phase += dt * speed.ripple
        swirl += dt * speed.clouds
        turn += dt * speed.turn
        run += dt * 3 * chase
        edge += dt * (0.15 + speed.turn * 0.4)
        if !gentle { spin += dt * (state == .thinking ? 0.07 : 0.03) }
        if !gentle, want.moon > 0 { moon += dt * speed.moon } else {  // back to where the logo has it, the short way round
            let d = Self.mod(-moon + .pi, 2 * .pi) - .pi
            moon += gentle ? d : d * ease(0.5)
        }
        if state == .speaking, !gentle, L > 0.45, clock - (waves.last?.at ?? -1) > 0.34 { waves.append(Wave(at: clock, a: L)) }
        waves.removeAll { clock - $0.at > 1.6 }
    }

    static func mod(_ a: Double, _ b: Double) -> Double { let r = a.truncatingRemainder(dividingBy: b); return r < 0 ? r + b : r }

    /// For the page's planet to carry on from here (`orb` there).
    var page: String {
        String(format: "{lvl:%.3f,clock:%.3f,phase:%.3f,swirl:%.3f,spin:%.3f,moon:%.3f,turn:%.3f,run:%.3f,edge:%.3f,energy:%.3f,glow:%.3f,chase:%.3f,waves:[]}",
               locale: Locale(identifier: "en_US_POSIX"), level, clock, phase, swirl, spin, moon, turn, run, edge, energy, glow, chase)
    }

    // ---- drawing ----

    static let dots: [(Double, Double, Double)] = [(0x3D, 0x7B, 0xFF), (0x2F, 0xC5, 0x8A), (0xF2, 0xC2, 0x30), (0xF0, 0x8A, 0x2E), (0xE8, 0x45, 0x3A)]
    private static func rgb(_ c: (Double, Double, Double), _ a: Double = 1) -> Color { Color(.sRGB, red: c.0 / 255, green: c.1 / 255, blue: c.2 / 255, opacity: a) }
    private static let red = (232.0, 69.0, 58.0), deep = (184.0, 48.0, 31.0), coral = (238.0, 106.0, 80.0), spot = (143.0, 36.0, 22.0)
    private static let clouds: [((Double, Double, Double), Double, Double)] = [((233, 166, 42), 0, 0.45), ((240, 122, 43), 2.1, 0.4), (coral, 4.2, 0.4)]
    private static let bands: [(y: Double, h: Double, color: (Double, Double, Double))] =
        [(-0.652, 0.152, deep), (-0.348, 0.087, coral), (-0.043, 0.196, deep), (0.304, 0.087, coral), (0.543, 0.13, deep)]
    private static let tilt = -20 * Double.pi / 180, orbit = (a: 1.909, b: 0.637), moonRadius = 0.174

    /// `unit` is the planet's radius at rest.
    func draw(_ context: GraphicsContext, center: CGPoint, unit: Double, state: State, ink: Color, gentle: Bool) {
        let L = level, cx = center.x, cy = center.y, all = Path(CGRect(x: cx - unit * 3, y: cy - unit * 3, width: unit * 6, height: unit * 6))
        let breath = gentle ? 0 : state == .waiting ? sin(clock * 1.1) : state == .thinking ? sin(clock * 2.2) : 0
        let R = unit * (1 + 0.012 * breath + (gentle ? 0 : (state == .speaking ? 0.1 : 0.02) * L))
        func circle(_ x: Double, _ y: Double, _ r: Double) -> Path { Path(ellipseIn: CGRect(x: x - r, y: y - r, width: r * 2, height: r * 2)) }
        func fade(_ c: (Double, Double, Double), _ a: Double) -> Gradient { Gradient(colors: [Self.rgb(c, a), Self.rgb(c, 0)]) }
        context.fill(all, with: .radialGradient(fade(Self.red, 0.14 + 0.32 * L), center: center, startRadius: R * 0.8, endRadius: unit * 1.5))
        for w in waves {
            let age = (clock - w.at) / 1.6
            context.stroke(circle(cx, cy, R + age * unit * 0.95), with: .color(Self.rgb(Self.dots[3], 0.4 * w.a * (1 - age))), lineWidth: unit * 0.022)
        }
        let push = gentle ? 0 : L * (state == .listening ? 1 : 0.5), co = cos(Self.tilt), si = sin(Self.tilt)
        func half(_ front: Bool) {
            var paths = [Path](repeating: Path(), count: 5)  // one fill per colour, not one per particle
            for p in Self.particles {
                let a = p.a + turn * (0.8 + p.s * 0.2), s = sin(a)
                guard (s > 0) == front else { continue }
                let far = p.r * (1 + push * (0.12 + 0.17 * sin(a * 3 + clock * 6 + p.ph)) + energy * 0.02 * sin(clock * 2 + p.ph))
                let c = chase > 0.05 ? Int(Self.mod((a / (2 * .pi) * 5 - run).rounded(.down), 5)) : p.c
                let x = cos(a) * Self.orbit.a * unit * far, y = s * Self.orbit.b * unit * far, r = unit * 0.0165 * p.s * (1 + L * 0.8) * (front ? 1.15 : 0.8)
                paths[c].addEllipse(in: CGRect(x: cx + x * co - y * si - r, y: cy + x * si + y * co - r, width: r * 2, height: r * 2))
            }
            for (c, path) in paths.enumerated() { context.fill(path, with: .color(Self.rgb(Self.dots[c], min(1, (front ? 1 : 0.55) * (0.35 + energy))))) }
            if (sin(moon) >= 0) == front {
                let x = cos(moon) * Self.orbit.a * unit, y = sin(moon) * Self.orbit.b * unit
                context.fill(circle(cx + x * co - y * si, cy + x * si + y * co, Self.moonRadius * unit * 0.8), with: .color(ink))
            }
        }
        half(false)
        var ball = context
        ball.clip(to: circle(cx, cy, R))
        ball.fill(all, with: .color(Self.rgb(Self.red)))
        for (k, cloud) in Self.clouds.enumerated() {
            let ang = swirl * (1 + Double(k) * 0.27) + cloud.1, rad = R * (0.3 + 0.14 * sin(swirl * 0.7 + Double(k) * 1.3))
            let at = CGPoint(x: cx + cos(ang) * rad, y: cy + sin(ang * 1.21) * rad * 0.7)
            ball.fill(all, with: .radialGradient(fade(cloud.0, cloud.2), center: at, startRadius: 0, endRadius: R * (0.55 + 0.15 * L)))
        }
        for (i, band) in Self.bands.enumerated() {
            let k = Double(i), amp = R * (0.012 + 0.04 * L * (1 - k * 0.08) + (state == .thinking && !gentle ? 0.01 : 0))
            let kx = (2.2 + k * 0.7) / R, ph = phase * (1 + k * 0.23) + k * 1.9
            var path = Path()
            let xs = (0...48).map { -R + Double($0) * R / 24 }
            path.addLines(xs.map { CGPoint(x: cx + $0, y: cy + band.y * R + amp * sin($0 * kx + ph)) }
                          + xs.reversed().map { CGPoint(x: cx + $0, y: cy + (band.y + band.h) * R + amp * sin($0 * kx + ph + 0.6)) })
            path.closeSubpath()
            ball.fill(path, with: .color(Self.rgb(band.color, 0.88)))
        }
        let drift = Self.mod(0.435 + spin + 1.3, 2.6) - 1.3, wide = max(0, 0.217 * R * (1 - 0.5 * pow(abs(drift), 3)))
        ball.fill(Path(ellipseIn: CGRect(x: cx + drift * R - wide, y: cy + 0.109 * R, width: wide * 2, height: 0.26 * R)), with: .color(Self.rgb(Self.spot)))
        ball.fill(all, with: .radialGradient(Gradient(colors: [.white.opacity(0.24), .white.opacity(0)]),
                                             center: CGPoint(x: cx - R * 0.4, y: cy - R * 0.45), startRadius: 0, endRadius: R * 0.95))
        ball.fill(all, with: .radialGradient(Gradient(colors: [.black.opacity(0), .black.opacity(0.24)]),
                                             center: CGPoint(x: cx + R * 0.3, y: cy + R * 0.45), startRadius: R * 0.2, endRadius: R * 1.1))
        half(true)
    }
}

/// The halo as a small picture, stretched over the screen: that is all the blur it needs, and it costs the phone far
/// less than blurring a full-size one 60 times a second.
final class OrbitHalo {
    private var size = CGSize.zero, w = 0, h = 0
    private var far: [Float] = [], angle: [Float] = [], bytes: [UInt8] = []

    private func measure(_ new: CGSize) {
        size = new
        let k = 72 / max(1, min(new.width, new.height)), r = 44 * k
        w = Int((new.width * k).rounded()); h = Int((new.height * k).rounded())
        far = []; angle = []
        far.reserveCapacity(w * h); angle.reserveCapacity(w * h)
        for y in 0..<h { for x in 0..<w {
            let dx = Double(x) + 0.5 - Double(w) / 2, dy = Double(y) + 0.5 - Double(h) / 2
            let qx = abs(dx) - Double(w) / 2 + r, qy = abs(dy) - Double(h) / 2 + r
            far.append(Float((r - hypot(max(qx, 0), max(qy, 0)) - min(max(qx, qy), 0)) / k))
            angle.append(Float(OrbitMotion.mod(atan2(dy, dx) / (2 * .pi) + 1, 1)))
        } }
        bytes = [UInt8](repeating: 0, count: w * h * 4)
    }

    func image(size new: CGSize, glow: Double, edge: Double) -> CGImage? {
        guard new.width > 0, new.height > 0, glow > 0.004 else { return nil }
        if new != size { measure(new) }
        let top = Float(min(1, glow * 1.5) * 235 / 255), wide = Float(9 + glow * 44), turn = Float(OrbitMotion.mod(edge / (2 * .pi), 1))
        let dots = OrbitMotion.dots.map { SIMD3<Float>(Float($0.0), Float($0.1), Float($0.2)) }
        for i in 0..<(w * h) {
            let d = far[i] / wide
            guard d <= 3 else { bytes[i * 4] = 0; bytes[i * 4 + 1] = 0; bytes[i * 4 + 2] = 0; bytes[i * 4 + 3] = 0; continue }
            var at = angle[i] - turn
            if at < 0 { at += 1 }
            at *= 5
            let k = Int(at) % 5, a = min(1, top * exp(-d * d * 0.9 - max(0, d) * 0.35))
            let c = (dots[k] + (dots[(k + 1) % 5] - dots[k]) * (at - Float(Int(at)))) * a  // premultiplied
            bytes[i * 4] = UInt8(c.x); bytes[i * 4 + 1] = UInt8(c.y); bytes[i * 4 + 2] = UInt8(c.z); bytes[i * 4 + 3] = UInt8(a * 255)
        }
        guard let data = CGDataProvider(data: Data(bytes) as CFData) else { return nil }
        return CGImage(width: w, height: h, bitsPerComponent: 8, bitsPerPixel: 32, bytesPerRow: w * 4, space: CGColorSpace(name: CGColorSpace.sRGB)!,
                       bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.premultipliedLast.rawValue), provider: data,
                       decode: nil, shouldInterpolate: true, intent: .defaultIntent)
    }
}
