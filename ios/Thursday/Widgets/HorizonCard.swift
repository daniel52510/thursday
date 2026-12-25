import SwiftUI

/// The stand with the screen off ("Horizon", 2026-12-25): the clock over the edge of her planet, and her moon marking
/// what's next. On the lock screen it's a card; StandBy shows the same view at twice the size, where iOS gives it the
/// middle of the screen only, so there the planet is a line that fades out before that area ends.
struct HorizonCard<Music: View>: View {
    /// A moon and what it marks: a time or a running countdown, over a short name.
    struct Moon: Hashable {
        enum Mark: Hashable { case text(String), countdown(Date) }
        var name: String
        var mark: Mark
        var color: Color?  // nil: ink
    }

    let moons: [Moon]        // the first two are shown
    let hasMusic: Bool
    let full: Bool           // StandBy
    let dimmed: Bool         // the always-on display
    @ViewBuilder let music: Music

    static var height: CGFloat { 160 }  // the most iOS gives a Live Activity
    private var ink: Color { dimmed ? Palette.muted : Palette.ink }
    private var faint: Color { dimmed ? Color(red: 0x8C / 255, green: 0x87 / 255, blue: 0x7C / 255) : Palette.muted }

    var body: some View {
        ZStack(alignment: .top) {
            planet
            VStack(spacing: hasMusic ? 6 : 0) {
                if full { centred } else { banner }
                if hasMusic { music.padding(.horizontal, full ? 24 : 0) }
            }
            .padding(.top, hasMusic ? 8 : full ? 10 : 16)
            .padding(.horizontal, full ? 0 : 20)
        }
        .frame(maxWidth: .infinity)
        .frame(height: Self.height, alignment: .top)
        .clipped()
    }

    // MARK: the clock

    /// iOS keeps this one current by itself. Text(Date.now, style: .time) is the time the card was last drawn.
    private func clock(_ size: CGFloat) -> some View {
        Text(.currentDate, format: Clock.format)
            .font(.custom("Newsreader16pt16pt-Regular", fixedSize: size))  // Widgets/Newsreader.ttf
            .kerning(-size * 0.03)
            .lineLimit(1)
            .minimumScaleFactor(0.6)
            .foregroundStyle(ink)
            .frame(height: size)
    }

    /// The lock screen: the clock on the left, what's next on the right.
    private var banner: some View {
        HStack(alignment: .top, spacing: 8) {
            clock(hasMusic ? 56 : moons.count > 1 ? 66 : 76)
                .multilineTextAlignment(.leading)
                .frame(maxWidth: .infinity, alignment: .leading)
            ForEach(moons.prefix(2).reversed(), id: \.self) { moon($0) }
            if moons.isEmpty { dot(nil).padding(.trailing, 14) }
        }
    }

    /// StandBy: the clock in the middle, a moon on each side along the planet's curve.
    private var centred: some View {
        HStack(alignment: .top, spacing: 0) {
            Group { if moons.count > 1 { moon(moons[1]) } else { Color.clear.frame(width: 1, height: 1) } }.frame(width: 68)
            clock(hasMusic ? 58 : 84)
                .multilineTextAlignment(.center)
                .frame(maxWidth: .infinity)
            Group { if let first = moons.first { moon(first) } else { dot(nil) } }.frame(width: 68)
        }
    }

    // MARK: her moon

    private func dot(_ color: Color?) -> some View {
        Circle().fill(color.map { $0.opacity(dimmed ? 0.75 : 1) } ?? ink).frame(width: 10, height: 10).padding(.top, 4)
    }

    private func moon(_ m: Moon) -> some View {
        VStack(spacing: 5) {
            dot(m.color)
            VStack(spacing: 1) {
                Text(m.name).foregroundStyle(faint)
                switch m.mark {
                case .text(let text): Text(text).foregroundStyle(ink)
                case .countdown(let ends): Text(timerInterval: Date.now...max(ends, .now), countsDown: true).monospacedDigit().foregroundStyle(ink)
                }
            }
            .font(.system(size: 12, weight: .medium))
            .lineLimit(1)
            .minimumScaleFactor(0.8)
            .multilineTextAlignment(.center)
        }
        .frame(width: 66)
        .accessibilityElement(children: .combine)
    }

    // MARK: her planet

    private var planet: some View {
        GeometryReader { box in
            let r: CGFloat = full ? 500 : 430, top: CGFloat = hasMusic ? 122 : full ? 126 : 118
            let line = Color(red: 0xA8 / 255, green: 0x40 / 255, blue: 0x2F / 255)
            ZStack {
                if full || dimmed {
                    Circle().stroke(dimmed ? line : Palette.signal, lineWidth: 1.5)
                } else {
                    Circle().fill(Palette.signal)
                    Circle().inset(by: 14).stroke(Palette.band, lineWidth: 6)
                    Circle().inset(by: 32).stroke(Palette.band, lineWidth: 9)
                }
            }
            .frame(width: r * 2, height: r * 2)
            .position(x: box.size.width / 2, y: top + r)
            .mask {
                LinearGradient(stops: full ? [.init(color: .clear, location: 0.02), .init(color: .black, location: 0.24),
                                              .init(color: .black, location: 0.76), .init(color: .clear, location: 0.98)]
                                           : [.init(color: .black, location: 0)], startPoint: .leading, endPoint: .trailing)
            }
        }
        .accessibilityHidden(true)
    }
}
