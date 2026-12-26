import AVFoundation

/// The Mac's music as it's played: its endless MP3 (music.phone_stream) decoded here and played under a second behind
/// (2026-12-25). HLS, which Safari needs, comes in 1 s pieces about 3 behind, so a skip or a seek was heard late, and a
/// stream just starting on the Mac left iOS waiting 10 s for more than there was.
/// A shaky connection gets a longer buffer each time it runs dry; one that fell behind jumps back to now.
final class LiveMusic: NSObject, URLSessionDataDelegate, @unchecked Sendable {
    enum State: String { case waiting, playing, failed }

    private let queue = DispatchQueue(label: "thursday.live-music", qos: .userInitiated)
    private let renderer = AVSampleBufferAudioRenderer()
    private let clock = AVSampleBufferRenderSynchronizer()
    private var session: URLSession?
    private var parser: AudioFileStreamID?
    private var converter: AVAudioConverter?
    private var mp3: AVAudioFormat?, pcm: AVAudioFormat?, shape: CMAudioFormatDescription?
    private var next = CMTime.zero          // where the next piece goes on the clock
    private var running = false, stopped = false, paused = false
    private var target = 0.5                // seconds buffered before it plays
    private var fades = 0
    private var flushed: NSObjectProtocol?
    private var now: State = .waiting
    private var dry = 0
    var log: @Sendable (String) -> Void = { _ in }

    /// Safe from any thread.
    var state: State { queue.sync { renderer.status == .failed ? .failed : now == .playing && ahead < 0 ? .waiting : now } }
    var buffered: Double { queue.sync { max(0, ahead) } }
    /// How far behind the newest sound it plays, evened out. Taken as each piece arrives: between two, the newest has aged.
    var lag: Double { queue.sync { smooth ?? max(0, ahead) } }
    private var smooth: Double?

    init(_ request: URLRequest, volume: Float) {
        super.init()
        renderer.volume = volume
        clock.delaysRateChangeUntilHasSufficientMediaData = false
        clock.addRenderer(renderer)
        // Headphones in or out: iOS drops what was queued.
        flushed = NotificationCenter.default.addObserver(forName: .AVSampleBufferAudioRendererWasFlushedAutomatically, object: renderer, queue: nil) { [weak self] _ in
            self?.queue.async { self?.refill() }
        }
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 6  // seconds without a byte; it's never silent, pauses are sent as silence
        config.timeoutIntervalForResource = 7 * 86400
        config.requestCachePolicy = .reloadIgnoringLocalAndRemoteCacheData
        let ops = OperationQueue()
        ops.underlyingQueue = queue
        ops.maxConcurrentOperationCount = 1
        session = URLSession(configuration: config, delegate: self, delegateQueue: ops)
        session?.dataTask(with: request).resume()
    }

    func stop() {
        session?.invalidateAndCancel()
        if let flushed { NotificationCenter.default.removeObserver(flushed) }
        queue.async { [self] in
            stopped = true
            session = nil
            clock.setRate(0, time: next)
            renderer.flush()
            if let parser { AudioFileStreamClose(parser) }
            parser = nil
        }
    }

    /// Something else has the phone's audio: what comes in meanwhile is dropped, so it's live again after.
    func pause(_ on: Bool) { queue.async { [self] in if paused != on { paused = on; refill() } } }

    /// A short fade: a cut clicks.
    func fade(to volume: Float) {
        queue.async { [self] in
            fades += 1
            let mine = fades, from = renderer.volume
            for step in 1...6 {
                queue.asyncAfter(deadline: .now() + .milliseconds(step * 18)) { [self] in
                    if fades == mine { renderer.volume = from + (volume - from) * Float(step) / 6 }
                }
            }
        }
    }

    // ---- on the queue ----

    private var ahead: Double { running ? (next - clock.currentTime()).seconds : 0 }

    private var filled = 0.0  // seconds queued since the last refill

    private func refill() {
        running = false
        smooth = nil
        filled = 0
        clock.setRate(0, time: next)
        renderer.flush()
        if now == .playing { now = .waiting }
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse,
                    completionHandler: @escaping (URLSession.ResponseDisposition) -> Void) {
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard code == 200 else {
            log("music: live stream answered \(code)")
            now = .failed
            return completionHandler(.cancel)
        }
        let me = Unmanaged.passUnretained(self).toOpaque()
        AudioFileStreamOpen(me, { me, stream, property, _ in
            guard property == kAudioFileStreamProperty_ReadyToProducePackets else { return }
            Unmanaged<LiveMusic>.fromOpaque(me).takeUnretainedValue().ready(stream)
        }, { me, bytes, count, data, packets in
            guard let packets else { return }
            Unmanaged<LiveMusic>.fromOpaque(me).takeUnretainedValue().decode(data, Int(bytes), packets, Int(count))
        }, kAudioFileMP3Type, &parser)
        completionHandler(.allow)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        guard !stopped, let parser else { return }
        data.withUnsafeBytes { raw in _ = AudioFileStreamParseBytes(parser, UInt32(raw.count), raw.baseAddress, []) }
        if running, clock.rate > 0 { smooth = smooth.map { $0 + (ahead - $0) / 8 } ?? ahead }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        guard !stopped else { return }
        log("music: live stream ended\((error as NSError?).map { ", \($0.domain) \($0.code)" } ?? "")")
        now = .failed
    }

    private func ready(_ stream: AudioFileStreamID) {
        var asbd = AudioStreamBasicDescription(), size = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
        guard AudioFileStreamGetProperty(stream, kAudioFileStreamProperty_DataFormat, &size, &asbd) == noErr,
              let from = AVAudioFormat(streamDescription: &asbd),
              let to = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: asbd.mSampleRate, channels: asbd.mChannelsPerFrame, interleaved: true),
              let made = AVAudioConverter(from: from, to: to) else { now = .failed; return }
        (mp3, pcm, converter, shape) = (from, to, made, to.formatDescription)
    }

    private func decode(_ data: UnsafeRawPointer, _ bytes: Int, _ packets: UnsafeMutablePointer<AudioStreamPacketDescription>, _ count: Int) {
        guard !paused, let mp3, let pcm, let converter, let shape, count > 0 else { return }
        let largest = (0..<count).map { Int(packets[$0].mDataByteSize) }.max() ?? 0
        let input = AVAudioCompressedBuffer(format: mp3, packetCapacity: AVAudioPacketCount(count), maximumPacketSize: largest)
        input.data.copyMemory(from: data, byteCount: min(bytes, Int(input.byteCapacity)))
        input.byteLength = UInt32(bytes)
        input.packetCount = AVAudioPacketCount(count)
        input.packetDescriptions?.update(from: packets, count: count)
        guard let out = AVAudioPCMBuffer(pcmFormat: pcm, frameCapacity: AVAudioFrameCount(count * 1152 + 1152)) else { return }
        var fed = false
        converter.convert(to: out, error: nil) { _, status in
            status.pointee = fed ? .noDataNow : .haveData
            defer { fed = true }
            return fed ? nil : input
        }
        guard out.frameLength > 0, let sample = Self.sample(out, shape, at: next) else { return }
        play(sample, seconds: Double(out.frameLength) / pcm.sampleRate)
    }

    private static func sample(_ pcm: AVAudioPCMBuffer, _ description: CMAudioFormatDescription, at time: CMTime) -> CMSampleBuffer? {
        let bytes = Int(pcm.frameLength) * Int(pcm.format.streamDescription.pointee.mBytesPerFrame)
        var block: CMBlockBuffer?, sample: CMSampleBuffer?
        guard let source = pcm.int16ChannelData?[0],
              CMBlockBufferCreateWithMemoryBlock(allocator: nil, memoryBlock: nil, blockLength: bytes, blockAllocator: nil, customBlockSource: nil,
                                                 offsetToData: 0, dataLength: bytes, flags: kCMBlockBufferAssureMemoryNowFlag, blockBufferOut: &block) == noErr,
              let block, CMBlockBufferReplaceDataBytes(with: source, blockBuffer: block, offsetIntoDestination: 0, dataLength: bytes) == noErr,
              CMAudioSampleBufferCreateReadyWithPacketDescriptions(allocator: nil, dataBuffer: block, formatDescription: description,
                                                                   sampleCount: CMItemCount(pcm.frameLength), presentationTimeStamp: time,
                                                                   packetDescriptions: nil, sampleBufferOut: &sample) == noErr else { return nil }
        return sample
    }

    private func play(_ sample: CMSampleBuffer, seconds: Double) {
        if running {
            if clock.rate == 0 { refill() }  // iOS stopped it
            else if ahead < 0.02 {
                dry += 1
                target = min(3, target + 0.4)
                log("music: ran dry (\(dry)), buffering \(String(format: "%.1f", target)) s")
                refill()
            } else if ahead > target + 1.5 {
                refill()  // a stall's worth came at once: back to now
            }
        }
        // (After a refill the clock stands at `next`, and this piece starts there.)
        renderer.enqueue(sample)
        next = next + CMTime(value: CMTimeValue(CMSampleBufferGetNumSamples(sample)), timescale: CMTimeScale(pcm?.sampleRate ?? 48000))
        filled += seconds
        if !running, filled >= target {
            running = true
            now = .playing
            clock.setRate(1, time: next - CMTime(seconds: filled, preferredTimescale: 48000))
        }
    }
}
