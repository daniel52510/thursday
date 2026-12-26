import Foundation
#if canImport(ThursdayKit)
import ThursdayKit
#endif

/// The wake word's three models on ONNX Runtime, the same runtime and files as the Mac's (ios/get_wake_files.sh).
final class WakeModels: WakeNetworks {
    struct Failure: Error, CustomStringConvertible { let description: String }

    private let melModel, embedModel, wordModel: OpaquePointer
    private var out = [Float](repeating: 0, count: 400 * 32)  // the longest answer: the melspectrogram of 4 s

    /// `find` gives the path of a model by its name.
    init(_ find: (String) -> String?) throws {
        var open: [OpaquePointer] = []
        do {
            for name in ["melspectrogram", "embedding_model", "hey_thursday_v2"] {
                guard let path = find(name) else { throw Failure(description: "\(name).onnx isn't in the app") }
                var why = [CChar](repeating: 0, count: 300)
                guard let model = wake_model_open(path, &why, why.count) else { throw Failure(description: "\(name): \(String(cString: why))") }
                open.append(model)
            }
        } catch {
            open.forEach { wake_model_close($0) }
            throw error
        }
        (melModel, embedModel, wordModel) = (open[0], open[1], open[2])
    }

    deinit { [melModel, embedModel, wordModel].forEach { wake_model_close($0) } }

    func mel(_ samples: [Float]) -> [Float]? { run(melModel, samples, [1, Int64(samples.count)]) }
    func embed(_ window: [Float]) -> [Float]? { run(embedModel, window, [1, 76, 32, 1]) }
    func score(_ features: [Float]) -> Float? { run(wordModel, features, [1, 16, 96])?.first }

    private func run(_ model: OpaquePointer, _ input: [Float], _ shape: [Int64]) -> [Float]? {
        let n = wake_model_run(model, input, shape, shape.count, &out, out.count)
        return n > 0 && n <= out.count ? Array(out[0..<n]) : nil
    }
}
