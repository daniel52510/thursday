// `swift run ThursdayKitChecks`: ThursdayKit's checks, runnable without Xcode (no XCTest or Testing with the command
// line tools). With THURSDAY_LIVE_SERVER and THURSDAY_LIVE_TOKEN set (a temporary admin device token), it also pairs
// against the real server and opens the real voice socket.
@preconcurrency import AVFoundation
import Foundation
import ThursdayKit

nonisolated(unsafe) var failures = 0
nonisolated(unsafe) var passes = 0
func check(_ ok: Bool, _ what: String, _ line: Int = #line) {
    if ok { passes += 1 } else { failures += 1; print("FAIL (line \(line)): \(what)") }
}

// ---- pairing links ----
let good = URL(string: "thursday://pair?server=https%3A%2F%2Fthursday.example.ts.net&code=abcdefghijklmnopqrstuvwx")!
check(PairLink(good)?.server.host == "thursday.example.ts.net", "a pairing link reads")
check(PairLink(URL(string: "https://pair?server=https://x.y&code=abcdefghijklmnopqrstuvwx")!) == nil, "another scheme isn't a pairing")
check(PairLink(URL(string: "thursday://pair?server=https://x.y&code=short")!) == nil, "a short code isn't a pairing code")
check(PairLink(URL(string: "thursday://pair?server=ftp://x.y&code=abcdefghijklmnopqrstuvwx")!) == nil, "only http(s) servers")
let creds = Credentials(server: URL(string: "https://thursday.example.ts.net")!, token: "tok")
check(creds.voiceURL?.absoluteString == "wss://thursday.example.ts.net/ws/voice?token=tok", "https -> wss voice URL")
check(Credentials(server: URL(string: "http://192.168.1.5:8000")!, token: "t").voiceURL?.scheme == "ws", "http -> ws")

// ---- what the app sends ----
func object(_ m: ClientMessage) -> [String: Any] { (try? JSONSerialization.jsonObject(with: m.json)) as? [String: Any] ?? [:] }
let start = object(.start(conversationID: "c1", followUp: true, timeZone: "America/New_York"))
check(start["type"] as? String == "start" && start["chunked"] as? Bool == true && start["follow_up"] as? Bool == true
      && start["conversation_id"] as? String == "c1", "start carries chunked, follow-up and the conversation")
check(object(.playbackEnded(underruns: 2, dryMs: 40))["dry_ms"] as? Int == 40, "playback_ended reports its dry time")
check(object(.hello)["role"] as? String == "ios", "the app says it's the iPhone app")

// ---- what the server says ----
func ev(_ s: String) -> ServerEvent? { ServerEvent.decode(Data(s.utf8)) }
check(ev(#"{"type":"state","state":"speaking"}"#) == .state(.speaking), "state")
check(ev(#"{"type":"caption","text":"Hi.","cps":15.5}"#) == .caption(text: "Hi.", charsPerSecond: 15.5), "caption")
check(ev(#"{"type":"audio_end","chunks":3}"#) == .audioEnd(chunks: 3), "audio_end")
check(ev(#"{"type":"stand","on":false,"error":"no wake model"}"#) == .stand(on: false, error: "no wake model"), "stand refused")
check(ev(#"{"type":"alarm","cue":"announce"}"#) == .announce(alarm: false), "she's about to speak first")
check(ev(#"{"type":"something_new"}"#) == .other("something_new"), "an unknown event is kept, not fatal")
check(ev("not json") == nil, "garbage is ignored")
check(ServerAudio.classify(Data("MUS0".utf8) + Data([1, 2])) == .music(Data([1, 2])), "music frames")
check(ServerAudio.classify(Data("MUA0".utf8) + Data([1, 2])) == .aac(Data([1, 2])), "compressed music frames")
check(ServerAudio.classify(Data("RIFF".utf8)) == .voice(Data("RIFF".utf8)), "a WAV is her voice")

// ---- her voice: WAV pieces ----
func wav(rate: Int, samples: [Int16]) -> Data {
    var d = Data("RIFF".utf8)
    func u32(_ v: Int) -> Data { withUnsafeBytes(of: UInt32(v).littleEndian) { Data($0) } }
    func u16(_ v: Int) -> Data { withUnsafeBytes(of: UInt16(v).littleEndian) { Data($0) } }
    d += u32(36 + samples.count * 2) + Data("WAVEfmt ".utf8) + u32(16) + u16(1) + u16(1) + u32(rate) + u32(rate * 2)
    d += u16(2) + u16(16) + Data("data".utf8) + u32(samples.count * 2)
    samples.forEach { d += withUnsafeBytes(of: $0.littleEndian) { Data($0) } }
    return d
}
let tone = (0..<24_000).map { Int16(sin(Double($0) * 2 * .pi * 440 / 24_000) * 8000) }
let piece = WAVPiece(wav(rate: 24_000, samples: tone))
check(piece?.sampleRate == 24_000 && abs((piece?.seconds ?? 0) - 1) < 0.001, "a 1 s WAV piece reads")
let played = piece?.buffer()  // kept: reading through floatChannelData of a temporary was a use-after-free
check(abs((played?.floatChannelData?[0][6] ?? 0) - Float(tone[6]) / 32768) < 1e-6, "as floats for the player")
check(WAVPiece(Data("RIFFxxxxWAVE".utf8)) == nil, "a WAV with no audio is refused")

// ---- the mic: any rate in, 16 kHz 32 ms frames out ----
let micFormat = AVAudioFormat(standardFormatWithSampleRate: 48_000, channels: 1)!
let framer = MicFramer(input: micFormat)!
var frames: [Data] = []
for chunk in 0..<10 {  // 1 s of a 440 Hz tone in 100 ms buffers, as the mic delivers it
    let buf = AVAudioPCMBuffer(pcmFormat: micFormat, frameCapacity: 4800)!
    buf.frameLength = 4800
    for i in 0..<4800 { buf.floatChannelData![0][i] = Float(sin(Double(chunk * 4800 + i) * 2 * .pi * 440 / 48_000) * 0.5) }
    frames += framer.frames(from: buf)
}
check(frames.count >= 29 && frames.count <= 31 && frames.allSatisfy { $0.count == 1024 }, "1 s of mic = ~31 frames of 1024 bytes (\(frames.count))")
let pcm = frames.flatMap { f in f.withUnsafeBytes { Array($0.bindMemory(to: Int16.self)) } }
var crossings = 0
for i in 1..<pcm.count where (pcm[i - 1] < 0) != (pcm[i] < 0) { crossings += 1 }
let hz = Double(crossings) / 2 / (Double(pcm.count) / 16_000)
check(abs(hz - 440) < 10, "the tone survives the rate change (\(Int(hz)) Hz)")

// ---- "Hey THURSDAY": the threshold, twice in a row ----
var gate = WakeGate()
check([0.1, 0.6, 0.2, 0.5, 0.7, 0.9].map { gate.feed(Float($0)) } == [false, false, false, false, true, false],
      "a single strong score doesn't wake her; two in a row do, once")

// ---- its arithmetic (WakeWord), with stand-ins for the models: what goes into each, and when ----
final class FakeNetworks: WakeNetworks {
    var mels: [[Float]] = [], windows: [[Float]] = [], features: [[Float]] = []
    func mel(_ x: [Float]) -> [Float]? { mels.append(x); return [Float](repeating: 10, count: max(1, x.count / 160 - 3) * 32) }
    func embed(_ x: [Float]) -> [Float]? { windows.append(x); return [Float](repeating: Float(windows.count), count: 96) }
    func score(_ x: [Float]) -> Float? { features.append(x); return x.last }
}
let nets = FakeNetworks(), word = WakeWord(nets)!
check(nets.mels[0].count == 64_000 && nets.windows.count == 16 && nets.features[0].count == 16 * 96, "it starts from 4 s of noise, 16 embeddings")
check(word.feed([Int16](repeating: 100, count: 1000)).isEmpty && word.feed([Int16](repeating: 100, count: 1700)).count == 2, "a score for each whole 80 ms, the rest kept")
check(nets.mels[1].count == 1280 && nets.mels[2].count == 1280 + 480, "80 ms at a time, with 30 ms of what came before")
check(nets.windows.last!.count == 76 * 32 && nets.windows.last!.first == 1 && nets.windows.last!.last == 3, "the newest at the end, scaled x/10 + 2")
check(abs(nets.mels[1][0] - 190) < 1.01, "a quiet mic is brought up to -44.7 dBFS (\(nets.mels[1][0]))")
_ = word.feed([Int16](repeating: 5, count: 1280 * 40))
check(nets.mels.last!.last == 20, "at most four times louder")
_ = word.feed([Int16](repeating: 8000, count: 1280))
check(nets.mels.last!.last == 8000 && word.gain == 1, "a loud one is left as it is")
word.reset()
_ = word.feed([Int16](repeating: 0, count: 1280))
check(nets.features.last!.first == 2 && nets.windows.last!.first == 1, "a reset forgets what it heard")

// ---- the voice session's rules ----
var s = VoiceSession()
check(s.handle(.audio(live: true)).isEmpty, "audio before the socket: nothing to do")
var out = s.handle(.connected)
check(out.first == .send(.hello) && s.state == .listening, "connected: hello, then listening")
check(s.streamsMic, "listening streams the mic")
check(s.handle(.server(.state(.thinking))) == [.haptic(.thinking)], "thinking: a haptic")
_ = s.handle(.server(.state(.speaking)))
check(s.handle(.firstAudioPlayed) == [.send(.playbackStarted)], "first audio: playback_started")
check(s.handle(.playbackFinished(underruns: 0, dryMs: 0)) == [.send(.playbackEnded(underruns: 0, dryMs: 0))], "played out")
out = s.handle(.server(.state(.idle)))
check(s.state == .listening && out == [.send(.start(conversationID: nil, followUp: false, timeZone: s.timeZone))],
      "after her reply: listening again (not a follow-up off a stand)")
check(s.handle(.server(.bargeIn)) == [.stopHerAudio], "talked over: her audio stops")
_ = s.handle(.server(.conversation(id: "c9", title: nil)))
check(s.conversationID == "c9", "the conversation is remembered for the next start")

out = s.handle(.tapMic)  // mute while listening
check(s.muted && out == [.send(.stop)] && !s.streamsMic, "mute while listening: stop, no mic")
_ = s.handle(.server(.state(.idle)))
out = s.handle(.tapMic)  // unmute
check(out.first == .ping && !out.contains(.send(.hello)) && s.state == .listening, "unmute: a ping, never a greeting")

out = s.handle(.audio(live: false))
check(s.state == .paused && out.contains(.stopHerAudio), "iOS took the audio: paused")
_ = s.handle(.audio(live: true))
check(s.state == .listening, "audio back: listening again")

var stand = VoiceSession(stand: true)
_ = stand.handle(.audio(live: true))
out = stand.handle(.connected)
check(out == [.send(.hello), .send(.stand(on: true)), .listenForWakeWord(true)] && stand.state == .wake && !stand.streamsMic,
      "a stand waits on the phone's wake word, mic not streamed")
check(stand.handle(.server(.state(.idle))).isEmpty && stand.state == .wake, "the server's idle doesn't end the wait")
out = stand.handle(.wakeWord)
check(out.prefix(3) == [.ping, .haptic(.heard), .listenForWakeWord(false)] && stand.state == .listening, "Hey THURSDAY: ping, listen")
_ = stand.handle(.server(.state(.speaking)))
out = stand.handle(.server(.state(.idle)))
check(out == [.send(.start(conversationID: nil, followUp: true, timeZone: stand.timeZone))], "after her reply on a stand: a follow-up window")
out = stand.handle(.server(.state(.idle)))  // (already listening: no change)
_ = stand.handle(.server(.state(.thinking)))
_ = stand.handle(.server(.state(.idle)))  // nothing was said (no reply): back to waiting
check(stand.state == .wake, "a window with nothing for her: back to waiting for Hey THURSDAY")
check(stand.handle(.server(.announce(alarm: false))) == [.ping], "she speaks first: a soft ping")
out = stand.handle(.tapOrb)
check(stand.state == .listening && out.first == .ping, "tap the orb on a stand: listen without the wake word")

var paused = VoiceSession(stand: true)
_ = paused.handle(.connected)
check(paused.state == .paused, "connected with iOS holding the audio: paused, not a clock that can't hear")

// ---- live: the real server ----
let env = ProcessInfo.processInfo.environment
if let server = env["THURSDAY_LIVE_SERVER"].flatMap(URL.init(string:)), let admin = env["THURSDAY_LIVE_TOKEN"] {
    var req = URLRequest(url: server.appending(path: "api/pair/start"))
    req.httpMethod = "POST"
    req.setValue("Bearer \(admin)", forHTTPHeaderField: "Authorization")
    let (data, _) = try await URLSession.shared.data(for: req)
    let code = (try JSONSerialization.jsonObject(with: data) as? [String: Any])?["code"] as? String ?? ""
    let link = PairLink(URL(string: "thursday://pair?server=\(server.absoluteString)&code=\(code)")!)!
    let paired = try await Pairing.claim(link, deviceName: "ThursdayKit check (delete me)")
    check(!paired.token.isEmpty, "live: the code became this device's token")
    do { _ = try await Pairing.claim(link); check(false, "live: a used code must be refused") }
    catch { check(error as? PairingError != nil, "live: a used code is refused (\(error.localizedDescription))") }
    print("LIVE_DEVICE_TOKEN=\(paired.token)")

    let socket = try VoiceSocket(credentials: paired)
    await socket.start()
    var got: [String] = []
    let deadline = Date().addingTimeInterval(8)
    for await e in socket.events {
        switch e {
        case .connected: got.append("connected"); await socket.send(.hello); await socket.send(.stand(on: true))
        case .server(.stand(let on, _)): got.append("stand \(on)"); await socket.send(.stand(on: false))
        case .server(let other): got.append("\(other)")
        case .disconnected(let why): got.append("disconnected: \(why)")
        case .audio: got.append("audio")
        case .text: break
        }
        if got.contains("stand false") || Date() > deadline { break }
    }
    await socket.stop()
    check(got.prefix(1) == ["connected"] && got.contains("stand true"), "live: the voice socket answers (\(got))")
}

// ---- the bars on the Live Activity ----
var wave = CardWave()
check([0.1, 0.9, 0.55, 0.3].allSatisfy { wave.feed($0) == nil }, "the bars wait for five levels")
check(wave.feed(0.8) == [0, 10, 5, 0, 10], "five levels, oldest first: a quiet room is a dot, a loud voice a full bar")
check((0..<5).map { _ in wave.feed(0.2) }.last! == [0, 0, 0, 0, 0], "silence brings them back to dots")
_ = wave.feed(1); wave.reset()
check((0..<5).map { _ in wave.feed(0) }.last! == [0, 0, 0, 0, 0] && wave.peak == 0, "his voice never shows in her bars")

// ---- how much data the music uses ----
let onWifi = MusicData(link: .wifi, metered: false, saver: false), onCell = MusicData(link: .cellular, metered: true, saver: false)
let asked = { (d: MusicData) in d.query.map { "\($0.name)=\($0.value ?? "")" }.joined(separator: "&") }
check(asked(onWifi) == "app=1", "Wi-Fi: the bitrate is left to the server")
check(asked(onCell) == "app=1&kbps=96", "cellular asks for 96")
check(MusicData(link: .cellular, metered: false, saver: false).kbps == 96, "cellular counts even when iOS doesn't call it expensive")
check(MusicData(link: .wifi, metered: true, saver: false).kbps == 96, "a hotspot or Low Data Mode on Wi-Fi asks for 96")
check(MusicData(link: .other, metered: true, saver: false).kbps == 96, "cellular under a VPN asks for 96")
check(MusicData(link: .wifi, metered: false, saver: true).kbps == 96, "Data saver asks for 96 on Wi-Fi")
check(onCell.reopens(from: onWifi) && onWifi.reopens(from: onCell), "leaving Wi-Fi and coming back open the stream again")
check(!onWifi.reopens(from: onWifi), "the same network again changes nothing")
var wifiSaver = onWifi; wifiSaver.saver = true
check(wifiSaver.reopens(from: onWifi), "turning Data saver on opens it again")
var cellSaver = onCell; cellSaver.saver = true
check(!cellSaver.reopens(from: onCell), "Data saver on cellular changes nothing: it's 96 already")
check(cellSaver.reopens(from: wifiSaver), "with Data saver on, a new network still gets a new stream")

check(onWifi.socketAsk() == #"{"type":"phone_music","on":true,"codec":"aac","kbps":64}"#, "with her voice on Wi-Fi: AAC at 64")
check(onCell.socketAsk().contains(#""kbps":48"#) && wifiSaver.socketAsk().contains(#""kbps":48"#), "with her voice on cellular or with Data saver: AAC at 48")
check(onCell.socketAsk(raw: true) == #"{"type":"phone_music","on":true}"#, "the raw sound when AAC can't be played")

// ---- compressed music with her voice ----
/// A 440 Hz tone as the server sends it: AAC-LC, 24 kHz mono, each frame with its 7-byte ADTS header.
func adtsTone(seconds: Double) -> [Data] {
    let pcm = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 24_000, channels: 1, interleaved: true)!
    let to = AVAudioFormat(settings: [AVFormatIDKey: kAudioFormatMPEG4AAC, AVSampleRateKey: 24_000, AVNumberOfChannelsKey: 1, AVEncoderBitRateKey: 48_000])!
    let encoder = AVAudioConverter(from: pcm, to: to)!, n = Int(seconds * 24_000)
    let tone = AVAudioPCMBuffer(pcmFormat: pcm, frameCapacity: AVAudioFrameCount(n))!
    tone.frameLength = AVAudioFrameCount(n)
    for i in 0..<n { tone.int16ChannelData![0][i] = Int16(12_000 * sin(2 * .pi * 440 * Double(i) / 24_000)) }
    nonisolated(unsafe) var fed = false
    var frames: [Data] = []
    while true {
        let out = AVAudioCompressedBuffer(format: to, packetCapacity: 8, maximumPacketSize: encoder.maximumOutputPacketSize)
        let status = encoder.convert(to: out, error: nil) { _, s in
            if fed { s.pointee = .endOfStream; return nil }
            fed = true; s.pointee = .haveData; return tone
        }
        for i in 0..<Int(out.packetCount) {
            let d = out.packetDescriptions![i], size = Int(d.mDataByteSize), all = size + 7
            // LC, 24 kHz (index 6), one channel, no CRC
            let head: [UInt8] = [0xFF, 0xF1, 0x40 | 6 << 2, 0x40 | UInt8(all >> 11), UInt8(all >> 3 & 0xFF), UInt8(all & 7) << 5 | 0x1F, 0xFC]
            frames.append(Data(head) + Data(bytes: out.data.advanced(by: Int(d.mStartOffset)), count: size))
        }
        if status != .haveData || out.packetCount == 0 { return frames }
    }
}
/// How long the sound is, its pitch by zero crossings, and its loudness, leaving out both ends.
func heard(_ pcm: Data) -> (seconds: Double, hz: Double, level: Double) {
    let all = pcm.withUnsafeBytes { Array($0.bindMemory(to: Int16.self)) }, x = Array(all.dropFirst(6000).dropLast(3000))
    guard x.count > 2 else { return (0, 0, 0) }
    let up = zip(x, x.dropFirst()).filter { $0 < 0 && $1 >= 0 }.count
    return (Double(all.count) / 24_000, Double(up) / (Double(x.count) / 24_000), (x.reduce(0.0) { $0 + Double($1) * Double($1) } / Double(x.count)).squareRoot())
}
func cutUp(_ whole: Data, _ size: Int) -> [Data] { stride(from: 0, to: whole.count, by: size).map { Data(whole[$0..<min(whole.count, $0 + size)]) } }
let toneAAC = adtsTone(seconds: 6).reduce(Data(), +)
for size in [97, 256, 1000, 4096] {
    let decoder = AacMusic(), sound = heard(cutUp(toneAAC, size).reduce(into: Data()) { $0.append(decoder.feed($1)) })
    check(abs(sound.seconds - 6) < 0.25 && abs(sound.hz - 440) < 3 && abs(sound.level - 8485) < 600, "AAC in pieces of \(size) bytes is the same tone (\(sound))")
}
let gapped = AacMusic(), holed = heard(cutUp(toneAAC, 250).enumerated().filter { ![40, 41, 77].contains($0.offset) }.reduce(into: Data()) { $0.append(gapped.feed($1.element)) })
check(holed.seconds > 5.4 && abs(holed.hz - 440) < 6 && !gapped.failed, "dropped pieces cost a moment, not the music (\(holed))")
let changed = AacMusic(), half = cutUp(toneAAC, 250).prefix(30).reduce(into: Data()) { $0.append(changed.feed($1)) }
changed.reset()
let again = heard(cutUp(toneAAC, 250).reduce(into: Data()) { $0.append(changed.feed($1)) })
check(!half.isEmpty && abs(again.seconds - 6) < 0.25 && abs(again.hz - 440) < 3, "a new encoder starts cleanly after a reset")
let noise = AacMusic()
for _ in 0..<40 { _ = noise.feed(Data(repeating: 7, count: 200)) }
check(noise.failed, "something that isn't AAC is noticed")

// ---- a DJ set on the lock screen ----
func djSet(_ json: String) -> DJSet? { (try? JSONSerialization.jsonObject(with: Data(json.utf8)) as? [String: Any]).flatMap { DJSet($0) } }
let playingSet = djSet(#"{"on":true,"playing":{"title":"Paper Lanterns","artist":"Mira Holt","art":"https://a/b.jpg","beat_period_s":0.5},"next":{"title":"Slow Motion Rain","artist":"The Night Ferries"},"mixing":null,"queue":[]}"#)!
check(playingSet.song == "Paper Lanterns · Mira Holt" && playingSet.next == "Slow Motion Rain" && playingSet.art == "https://a/b.jpg" && !playingSet.mixing, "a set: the song and what's next")
check(playingSet.lookAgain == 4, "looked at every 4 s")
let mixingSet = djSet(#"{"on":true,"playing":{"title":"A","beat_period_s":0.5},"next":{"title":"B"},"mixing":{"mode":"mix","progress":0.75,"beats":16}}"#)!
check(mixingSet.mixing && abs(mixingSet.lookAgain - 2.3) < 0.01, "a mix with 2 s to go is looked at just after it ends (\(mixingSet.lookAgain))")
check(djSet(#"{"on":true,"playing":{"title":"A"},"mixing":{"mode":"cut"}}"#)!.lookAgain == 2, "a mix without numbers: 2 s")
check(djSet(#"{"on":true,"playing":{"title":"A","beat_period_s":0.5},"mixing":{"progress":1,"beats":16}}"#)!.lookAgain == 0.5, "never faster than twice a second")
check(djSet(#"{"on":true,"playing":{"title":"A"},"next":null,"queue":[{"title":"C","requested":true}]}"#)!.next == "C", "nothing cued yet: his request is what's next")
let oldSet = djSet(#"{"on":true,"playing":"Mira Holt - Rain - Live","next":"Ode - Marble"}"#)!
check(oldSet.title == "Rain - Live" && oldSet.artist == "Mira Holt" && oldSet.next == "Marble", "songs as text, from an older server")
check(djSet(#"{"on":true,"playing":null}"#)!.song.isEmpty && djSet(#"{"on":false,"playing":{"title":"A"}}"#)!.title.isEmpty, "getting ready, and over: no song")
check(djSet(#"{"on":false,"error":"abc: refused"}"#)!.error == "abc: refused" && playingSet.error.isEmpty, "why a set ended, for the log")
check(djSet(#"{"detail":"Not Found"}"#) == nil, "not the DJ's answer")

print(failures == 0 ? "ALL \(passes) CHECKS PASSED" : "\(failures) FAILED, \(passes) passed")
exit(failures == 0 ? 0 : 1)
