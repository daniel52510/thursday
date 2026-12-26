import Foundation

/// The three models behind "Hey THURSDAY": whoever runs them (the app: WakeModels, on ONNX Runtime), one input at a time.
public protocol WakeNetworks: AnyObject {
    /// melspectrogram.onnx: 16 kHz samples (int16 values, as floats) -> 32 numbers for every 10 ms.
    func mel(_ samples: [Float]) -> [Float]?
    /// embedding_model.onnx: 76 x 32 of those -> 96 numbers.
    func embed(_ window: [Float]) -> [Float]?
    /// hey_thursday_v2.onnx: the last 16 x 96 -> how sure it is, 0...1.
    func score(_ features: [Float]) -> Float?
}

/// "Hey THURSDAY" on the phone: wake.py's WakeWord, step for step, so a clip scores the same here as on the Mac
/// (ios/wake_scores.sh compares them). Feed it 16 kHz int16 audio; it answers with a score for each 80 ms.
public final class WakeWord {
    public static let chunk = 1280             // 80 ms at 16 kHz
    static let context = 160 * 3               // 30 ms of what came before, for the melspectrogram's window
    static let bins = 32, window = 76, width = 96, depth = 16
    /// The loudest 80 ms of the last ~3 s is brought up to this before scoring, at most four times louder: a phone's
    /// mic comes in quieter than the satellite's (voice_ws STAND_LEVEL_DBFS).
    public static let level: Double = -44.7
    static let maxGain: Double = 4

    private let networks: WakeNetworks
    private let start: [Float]                 // what it has "heard" before it hears anything (see init)
    private var raw: [Int16] = [], pending: [Int16] = []
    private var spec: [Float] = [], features: [Float] = []
    private var loud: [Double] = []            // the last ~3 s, one RMS per 80 ms
    public private(set) var gain: Double = 1

    /// Nil when a model doesn't run. openWakeWord starts from four seconds of noise, not silence: worked out once here
    /// (it takes a moment), and gone back to at every reset.
    public init?(_ networks: WakeNetworks) {
        self.networks = networks
        var seed: UInt64 = 0x7468757273646179   // the same noise every time
        let noise = (0..<16_000 * 4).map { _ -> Float in
            seed = seed &* 6364136223846793005 &+ 1442695040888963407
            return Float(Int(seed >> 33) % 2000 - 1000)
        }
        guard let mel = networks.mel(noise) else { return nil }
        let spec = Self.scaled(mel), rows = spec.count / Self.bins
        var all: [Float] = []
        for first in stride(from: 0, through: rows - Self.window, by: 8).suffix(Self.depth) {
            guard let one = networks.embed(Array(spec[first * Self.bins..<(first + Self.window) * Self.bins])), one.count == Self.width else { return nil }
            all += one
        }
        guard all.count == Self.depth * Self.width, networks.score(all) != nil else { return nil }
        start = all
        reset()
    }

    /// Forgets what it heard: after a wake, and whenever it hasn't been listening for a while.
    public func reset() {
        raw = []; pending = []; loud = []
        gain = 1
        spec = [Float](repeating: 1, count: Self.window * Self.bins)
        features = start
    }

    public func feed(_ samples: [Int16]) -> [Float] {
        pending += samples
        var scores: [Float] = [], at = 0
        while pending.count - at >= Self.chunk {
            if let score = step(Array(pending[at..<at + Self.chunk])) { scores.append(score) }
            at += Self.chunk
        }
        pending.removeFirst(at)
        return scores
    }

    private func step(_ chunk: [Int16]) -> Float? {
        let mean = chunk.reduce(0.0) { $0 + Double($1) * Double($1) } / Double(chunk.count)
        loud = (loud + [mean.squareRoot() + 1e-9]).suffix(38)
        gain = min(Self.maxGain, max(1, pow(10, Self.level / 20) * 32768 / (loud.max() ?? 1)))
        raw += gain == 1 ? chunk : chunk.map { Int16(max(-32768, min(32767, Double($0) * gain))) }
        raw = raw.suffix(Self.chunk + Self.context)
        guard let mel = networks.mel(raw.map(Float.init)) else { return nil }
        spec = Array((spec + Self.scaled(mel)).suffix(Self.window * Self.bins))
        guard let feature = networks.embed(spec) else { return nil }
        features = Array((features + feature).suffix(Self.depth * Self.width))
        return networks.score(features)
    }

    /// The loudest 80 ms lately, in dBFS (for the log).
    public var peak: Double { 20 * log10((loud.max() ?? 1e-9) / 32768) }

    private static func scaled(_ mel: [Float]) -> [Float] { mel.map { $0 / 10 + 2 } }
}
