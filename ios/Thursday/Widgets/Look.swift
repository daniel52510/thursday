import AppIntents
import SwiftUI

/// What the cards and widgets share (2026-12-25): the stand's serif for the thing that matters, quiet sans for the rest,
/// her mark drawn without a tile, and one kind of round button.
enum Look {
    static func serif(_ size: CGFloat) -> Font { .custom("Newsreader16pt16pt-Regular", fixedSize: size) }  // Widgets/Newsreader.ttf
    static let small = Font.system(size: 13, weight: .medium)

    /// "Money Maker (feat. Pharrell) · Ludacris" as a title and an artist, without the guests: they never fit.
    static func song(_ text: String) -> (title: String, artist: String) {
        let parts = text.components(separatedBy: " · ")
        let artist = parts.count > 1 ? parts.last! : ""
        return (title(parts.count > 1 ? parts.dropLast().joined(separator: " · ") : text), artist)
    }

    static func title(_ text: String) -> String {
        let short = text.replacingOccurrences(of: #"\s*[\(\[](feat|ft|with)\b\.?[^\)\]]*[\)\]]?"#, with: "", options: [.regularExpression, .caseInsensitive])
        return short.isEmpty ? text : short
    }
}

/// Her planet, orbit and moon: the page's own mark (#mark in static/index.html), on whatever is behind it.
struct Mark: View {
    var size: CGFloat = 36
    var ink = Palette.ink

    var body: some View {
        Canvas { context, box in
            context.scaleBy(x: box.width / 96, y: box.height / 96)
            let small = size < 26  // no bands, a heavier line
            let line: CGFloat = small ? 5 : 4
            func orbit(_ from: Double) -> Path {
                Path { $0.addArc(center: .zero, radius: 1, startAngle: .degrees(from), endAngle: .degrees(from + 180), clockwise: false) }
                    .applying(CGAffineTransform(translationX: 48, y: 48).rotated(by: -20 * .pi / 180).scaledBy(x: 42, y: 14))
            }
            let planet = Path(ellipseIn: CGRect(x: 26, y: 26, width: 44, height: 44))
            context.drawLayer { layer in
                layer.stroke(orbit(180), with: .color(ink), lineWidth: line)
                layer.fill(planet, with: .color(Palette.signal))
                if !small {
                    layer.drawLayer { bands in
                        bands.clip(to: planet)
                        for (y, h) in [(35, 4), (49, 5), (62, 4)] as [(CGFloat, CGFloat)] {
                            bands.fill(Path(CGRect(x: 20, y: y, width: 56, height: h)), with: .color(Palette.band))
                        }
                    }
                }
                layer.blendMode = .destinationOut  // the orbit passes in front, with a gap around it
                layer.stroke(orbit(0), with: .color(.black), lineWidth: small ? 12 : 10)
                layer.blendMode = .normal
                layer.stroke(orbit(0), with: .color(ink), lineWidth: line)
                layer.fill(Path(ellipseIn: CGRect(x: 87.5 - 6.5, y: 33.6 - 6.5, width: 13, height: 13)), with: .color(ink))
            }
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }
}

/// Orbit, tiny (2026-12-25): the mark with its ring as dots in the five colours, for the cards. iOS draws a card once and
/// leaves it, so it can't turn by itself: the colours move one step round with each thing she does (`turn`), and iOS
/// fades from one to the next. Bright while they talk, dim while she waits, grey when she can't hear.
struct TinyOrbit: View {
    let state: String
    let turn: Int
    var size: CGFloat = 36
    var ink = Palette.ink
    @Environment(\.isLuminanceReduced) private var dimmed

    private static let colors = [(0x3D, 0x7B, 0xFF), (0x2F, 0xC5, 0x8A), (0xF2, 0xC2, 0x30), (0xF0, 0x8A, 0x2E), (0xE8, 0x45, 0x3A)]
        .map { Color(red: Double($0.0) / 255, green: Double($0.1) / 255, blue: Double($0.2) / 255) }
    private static let count = 20

    private var busy: Bool { ["listening", "thinking", "speaking"].contains(state) }
    private var deaf: Bool { ["paused", "offline"].contains(state) }

    private func color(_ i: Int) -> Color {
        if deaf { return Palette.muted }
        // Thinking: each colour together, chasing the next round the ring. Otherwise mixed, as in the app.
        return Self.colors[((state == "thinking" ? i * 5 / Self.count : i) + 5 - turn) % 5]
    }

    private func half(front: Bool) -> some View {
        let unit = size / 96, wide = busy ? 44.0 : 42.0, dot = unit * (size < 26 ? 8.5 : 7) * (busy ? 1.1 : 0.9)
        return ZStack {
            ForEach(front ? Array(0..<Self.count / 2) : Array(Self.count / 2..<Self.count), id: \.self) { i in
                let a = (Double(i) + 0.5) / Double(Self.count) * 2 * .pi, x = cos(a) * wide, y = sin(a) * 14, t = -20 * Double.pi / 180
                Circle().fill(color(i)).frame(width: front ? dot : dot * 0.8, height: front ? dot : dot * 0.8)
                    .offset(x: (x * cos(t) - y * sin(t)) * unit, y: (x * sin(t) + y * cos(t)) * unit)
            }
        }
        .opacity((busy ? 1 : 0.6) * (front ? 1 : 0.65) * (dimmed ? 0.7 : 1))
    }

    var body: some View {
        ZStack {
            half(front: false)
            Circle().fill(Palette.signal).frame(width: size * 44 / 96, height: size * 44 / 96)
            half(front: true)
            Circle().fill(ink).frame(width: size * 13 / 96, height: size * 13 / 96).offset(x: size * 39.5 / 96, y: size * -14.4 / 96)
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }
}

/// A round button: cream for the one that matters, soft for the others.
struct RoundButton<Intent: AppIntent>: View {
    let intent: Intent
    let icon: String
    let label: String
    var size: CGFloat = 36
    var main = true
    @Environment(\.isLuminanceReduced) private var dimmed

    var body: some View {
        Button(intent: intent) {
            Image(systemName: icon)
                .font(.system(size: size * 0.38, weight: .semibold))
                .contentTransition(.symbolEffect(.replace))
                .foregroundStyle(main ? Palette.ground : Palette.ink)
                .frame(width: size, height: size)
                .background(Circle().fill(main ? Palette.ink : Palette.ink.opacity(0.12)))
                .contentShape(Circle().inset(by: -5))
        }
        .buttonStyle(.plain)
        .opacity(dimmed ? 0.55 : 1)
        .accessibilityLabel(label)
    }
}

struct Hairline: View {
    var body: some View { Rectangle().fill(Palette.ink.opacity(0.1)).frame(height: 1) }
}
