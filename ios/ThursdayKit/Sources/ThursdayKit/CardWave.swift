import Foundation

/// The five bars on the Live Activity (2026-12-26), from real sound: a level ten times a second in, and every half second
/// the five last ones out, oldest first, each 0 (a dot) to 10. iOS glides from one set to the next; it doesn't let a card
/// move by itself, and a card updated much more often may be slowed down.
public struct CardWave: Sendable {
    public static let every = 0.1
    private var heard: [Int] = []
    public private(set) var peak: Float = 0

    public init() {}

    /// `level` is 0...1 (-60 to -10 dBFS); a quiet room is around 0.2. nil: not five yet.
    public mutating func feed(_ level: Float) -> [Int]? {
        peak = max(peak, level)
        heard.append(Int((max(0, min(1, (level - 0.3) / 0.5)) * 10).rounded()))
        guard heard.count == 5 else { return nil }
        defer { heard = [] }
        return heard
    }

    /// The other one talks now, or nobody.
    public mutating func reset() { heard = []; peak = 0 }
}
