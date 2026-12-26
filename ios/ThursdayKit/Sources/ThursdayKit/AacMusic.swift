import AudioToolbox
@preconcurrency import AVFoundation
import Foundation

/// The Mac's music with her voice, compressed (2026-12-26): "MUA0" + AAC-LC in ADTS, cut anywhere, in; the 24 kHz mono
/// int16 that "MUS0" carries out, so it plays the same way. About 22 MB an hour at 48 kbps; the raw sound is 173.
/// Used from one thread.
public final class AacMusic: @unchecked Sendable {
    public static let rate: Double = 24_000

    private var stream: AudioFileStreamID?
    private var converter: AVAudioConverter?
    private var out = Data()
    private var fruitless = 0
    /// It can't be read (30 pieces and never a sound): ask for the raw sound instead.
    public var failed: Bool { fruitless > 30 }

    public init() {}
    deinit { if let stream { AudioFileStreamClose(stream) } }

    /// A new encoder on the server, or a new connection: what was half in belongs to the old one.
    public func reset() {
        if let stream { AudioFileStreamClose(stream) }
        stream = nil
        converter = nil
        fruitless = 0
    }

    public func feed(_ data: Data) -> Data {
        guard !data.isEmpty else { return Data() }
        if stream == nil {
            AudioFileStreamOpen(Unmanaged.passUnretained(self).toOpaque(), { me, stream, property, _ in
                guard property == kAudioFileStreamProperty_ReadyToProducePackets else { return }
                Unmanaged<AacMusic>.fromOpaque(me).takeUnretainedValue().ready(stream)
            }, { me, bytes, count, data, packets in
                guard let packets else { return }
                Unmanaged<AacMusic>.fromOpaque(me).takeUnretainedValue().decode(data, Int(bytes), packets, Int(count))
            }, kAudioFileAAC_ADTSType, &stream)
        }
        guard let stream else { fruitless += 1; return Data() }
        out = Data()
        let status = data.withUnsafeBytes { AudioFileStreamParseBytes(stream, UInt32($0.count), $0.baseAddress, []) }
        if status != noErr {  // it lost the thread: start over with the next piece
            let tries = fruitless
            reset()
            fruitless = tries
        }
        fruitless = out.isEmpty ? fruitless + 1 : 0
        return out
    }

    private func ready(_ stream: AudioFileStreamID) {
        var asbd = AudioStreamBasicDescription(), size = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
        guard AudioFileStreamGetProperty(stream, kAudioFileStreamProperty_DataFormat, &size, &asbd) == noErr,
              let from = AVAudioFormat(streamDescription: &asbd),
              let to = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: Self.rate, channels: 1, interleaved: true) else { return }
        converter = AVAudioConverter(from: from, to: to)
    }

    private func decode(_ data: UnsafeRawPointer, _ bytes: Int, _ packets: UnsafeMutablePointer<AudioStreamPacketDescription>, _ count: Int) {
        guard let converter, count > 0, bytes > 0 else { return }
        let from = converter.inputFormat, largest = (0..<count).map { Int(packets[$0].mDataByteSize) }.max() ?? 0
        guard largest > 0 else { return }
        let input = AVAudioCompressedBuffer(format: from, packetCapacity: AVAudioPacketCount(count), maximumPacketSize: largest)
        // One by one, close together: the packets can lie apart in `data`, with their headers between them.
        var at = 0
        for i in 0..<count {
            let n = Int(packets[i].mDataByteSize)
            guard at + n <= Int(input.byteCapacity), Int(packets[i].mStartOffset) + n <= bytes else { return }
            input.data.advanced(by: at).copyMemory(from: data.advanced(by: Int(packets[i].mStartOffset)), byteCount: n)
            input.packetDescriptions?[i] = AudioStreamPacketDescription(mStartOffset: Int64(at), mVariableFramesInPacket: 0, mDataByteSize: UInt32(n))
            at += n
        }
        input.byteLength = UInt32(at)
        input.packetCount = AVAudioPacketCount(count)
        let frames = Double(count) * Double(max(1024, from.streamDescription.pointee.mFramesPerPacket)) * Self.rate / from.sampleRate
        guard let pcm = AVAudioPCMBuffer(pcmFormat: converter.outputFormat, frameCapacity: AVAudioFrameCount(frames) + 2048) else { return }
        final class Once: @unchecked Sendable { var fed = false }  // the converter asks synchronously, on this thread
        let once = Once()
        var error: NSError?
        converter.convert(to: pcm, error: &error) { _, status in
            if once.fed { status.pointee = .noDataNow; return nil }
            once.fed = true
            status.pointee = .haveData
            return input
        }
        guard error == nil, pcm.frameLength > 0, let samples = pcm.int16ChannelData?[0] else { return }
        out.append(Data(buffer: UnsafeBufferPointer(start: samples, count: Int(pcm.frameLength))))
    }
}
