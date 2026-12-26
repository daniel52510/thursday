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

/// Without a charger, whether a resting stand may keep the screen on: with more than 20% left, and while the phone has been
/// standing still for a moment and isn't face down. In a pocket or a hand it locks as usual.
struct StandKeep {
    static let lowest = 0.2, settle: TimeInterval = 20, moved = 0.25
    private var last: (x: Double, y: Double, z: Double)?
    private var since: Date?

    /// Gravity along the short side, the long side and out of the screen (face up is z = -1).
    mutating func step(x: Double, y: Double, z: Double, now: Date = .now) {
        if let l = last, ((x - l.x) * (x - l.x) + (y - l.y) * (y - l.y) + (z - l.z) * (z - l.z)).squareRoot() < Self.moved { return }
        last = (x, y, z); since = now
    }

    mutating func forget() { last = nil; since = nil }

    func keeps(battery: Double, now: Date = .now) -> Bool {
        guard battery > Self.lowest, let last, let since else { return false }  // unknown is -1
        return last.z < 0.8 && now.timeIntervalSince(since) >= Self.settle
    }
}
