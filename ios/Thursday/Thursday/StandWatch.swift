import Foundation

/// When the phone counts as put on its stand: charging and held up sideways for a moment. Lying flat on a pad isn't,
/// nor is turning it over in the hand. Opened once each time it's put there: ended by hand, it stays ended until he
/// picks the phone up (or unplugs it) and puts it back.
struct StandWatch {
    enum Step { case nothing, arrived, left }
    static let settle: TimeInterval = 2.5, leave: TimeInterval = 2
    private(set) var there = false
    private var since: Date?  // it has looked the other way since then

    /// Gravity along the phone's short side (x) and out of its screen (z), each -1...1.
    static func sideways(x: Double, z: Double) -> Bool { abs(x) > 0.68 && abs(z) < 0.74 }

    mutating func step(charging: Bool, x: Double, z: Double, now: Date = .now) -> Step {
        let looks = charging && Self.sideways(x: x, z: z)
        guard looks != there else { since = nil; return .nothing }
        let began = since ?? now
        since = began
        guard now.timeIntervalSince(began) >= (looks ? Self.settle : Self.leave) else { return .nothing }
        there = looks
        since = nil
        return looks ? .arrived : .left
    }
}
