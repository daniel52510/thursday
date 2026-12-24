@preconcurrency import AVFoundation
import Foundation

/// The mic as the server wants it: 16 kHz mono int16 in 32 ms frames (512 samples, voice_ws FRAME_BYTES = 1024).
/// AVAudioConverter does the rate change with a real low-pass filter (the web page averaged every 3 samples).
public final class MicFramer: @unchecked Sendable {
    public static let rate: Double = 16_000
    public static let frameSamples = 512

    private let converter: AVAudioConverter
    private let outFormat: AVAudioFormat
    private var pending: [Int16] = []

    public init?(input: AVAudioFormat) {
        guard let out = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: Self.rate, channels: 1, interleaved: true),
              let conv = AVAudioConverter(from: input, to: out) else { return nil }
        outFormat = out
        converter = conv
    }

    /// One mic buffer in, every whole frame it completes out (as little-endian int16 bytes).
    public func frames(from buffer: AVAudioPCMBuffer) -> [Data] {
        let ratio = Self.rate / buffer.format.sampleRate
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * ratio + 32)
        guard let out = AVAudioPCMBuffer(pcmFormat: outFormat, frameCapacity: capacity) else { return [] }
        final class Once: @unchecked Sendable { var fed = false }  // the converter asks synchronously, on this thread
        let once = Once()
        var error: NSError?
        converter.convert(to: out, error: &error) { _, status in
            if once.fed { status.pointee = .noDataNow; return nil }
            once.fed = true
            status.pointee = .haveData
            return buffer
        }
        guard error == nil, let samples = out.int16ChannelData?[0] else { return [] }
        pending.append(contentsOf: UnsafeBufferPointer(start: samples, count: Int(out.frameLength)))
        var frames: [Data] = []
        while pending.count >= Self.frameSamples {
            let frame = pending.prefix(Self.frameSamples)
            frames.append(frame.withUnsafeBufferPointer { Data(buffer: $0) })
            pending.removeFirst(Self.frameSamples)
        }
        return frames
    }

    public func reset() { pending.removeAll(); converter.reset() }
}

/// One WAV piece of her voice (the server sends 16-bit PCM WAV, one per sentence).
public struct WAVPiece: Equatable, Sendable {
    public let sampleRate: Double
    public let channels: Int
    public let samples: [Int16]

    public var seconds: Double { Double(samples.count / max(channels, 1)) / sampleRate }

    public init?(_ data: Data) {
        let bytes = [UInt8](data)
        guard bytes.count >= 12, bytes[0..<4].elementsEqual("RIFF".utf8), bytes[8..<12].elementsEqual("WAVE".utf8) else {
            return nil
        }
        func u16(_ i: Int) -> Int { Int(bytes[i]) | Int(bytes[i + 1]) << 8 }
        func u32(_ i: Int) -> Int { u16(i) | u16(i + 2) << 16 }
        var i = 12, rate = 0, channels = 0, bits = 0
        var pcm: ArraySlice<UInt8>?
        while i + 8 <= bytes.count {
            let id = String(decoding: bytes[i..<i + 4], as: UTF8.self), size = u32(i + 4)
            let body = i + 8
            if id == "fmt ", body + 16 <= bytes.count {
                channels = u16(body + 2); rate = u32(body + 4); bits = u16(body + 14)
            } else if id == "data" {
                pcm = bytes[body..<min(bytes.count, body + size)]  // a streamed WAV may say more than it has
                break
            }
            i = body + size + (size & 1)
        }
        guard let pcm, rate > 0, channels > 0, bits == 16 else { return nil }
        let n = pcm.count / 2
        var out = [Int16](repeating: 0, count: n)
        out.withUnsafeMutableBytes { dst in
            pcm.withUnsafeBytes { src in dst.copyMemory(from: UnsafeRawBufferPointer(rebasing: src[0..<n * 2])) }
        }
        sampleRate = Double(rate)
        self.channels = channels
        samples = out.map { Int16(littleEndian: $0) }
    }

    /// As a float buffer for AVAudioPlayerNode, at its own rate (the engine converts to the output's).
    public func buffer() -> AVAudioPCMBuffer? {
        guard let format = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: sampleRate,
                                         channels: AVAudioChannelCount(channels), interleaved: false),
              let buf = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(samples.count / channels))
        else { return nil }
        buf.frameLength = buf.frameCapacity
        for ch in 0..<channels {
            let dst = buf.floatChannelData![ch]
            for f in 0..<Int(buf.frameLength) { dst[f] = Float(samples[f * channels + ch]) / 32768 }
        }
        return buf
    }
}
