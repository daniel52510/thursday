import AVFoundation
import Foundation
import Network
import ThursdayKit
import UIKit

/// "This iPhone" in the app: the Mac's music, played natively. As the page's <audio>, iOS treated it as ordinary media:
/// StandBy and the lock screen showed the system's Now Playing in front of THURSDAY's Live Activity. Played here it
/// doesn't publish to Now Playing, so THURSDAY's own card (song, play/pause, next) is what shows.
///
/// LiveMusic plays it, about half a second behind the Mac (2026-12-25). If that fails twice it's the HLS stream
/// (music.hls_touch, about 3 s behind) for the next two tries, and so on.
///
/// While voice mode is open the same music also comes over the voice socket (NativeVoice.routePhoneMusic), where echo
/// cancellation keeps it out of the mic and it goes down under her at once. This stream then stays connected but
/// silent, and is heard again when that one stops.
///
/// On cellular it asks for less (MusicData), and it's opened again when the network under it changes.
///
/// While it's on it's looked at each second and brought back. (His own pause pauses the Mac's player; the stream stays
/// on.) A call or another app taking the audio is AudioHold's.
@MainActor
final class PhoneMusic {
    private var live: LiveMusic?
    private var player: AVPlayer?
    private var source: (server: URL, headers: [String: String])?
    private var watch: Task<Void, Never>?
    private var quiet = 0        // seconds without playing
    private var failures = 0     // streams in a row that never played
    private var last = ""
    private var asked = Date()
    private(set) var restarts = 0
    private(set) var startedAt = Date.distantPast
    private var viaVoiceAt: Date?  // the last music that came over the voice socket
    /// Whether it's to be silent for his pause or skip: for the voice socket's copy too.
    var onHush: ((Bool) -> Void)?
    /// How far behind the voice socket's copy is, in seconds.
    var voiceAhead: () -> Double = { 0 }
    private(set) var on = false
    /// Paused by him: silent at once, while the Mac's own pause is on its way here.
    private var hushedAt: Date?
    /// What's playing is a DJ set: a skip is a mix to hear, not something to hide, and a pause ends it.
    var mixed = false
    /// Skipping or moving in the song: silent from the tap until the new place gets here.
    private var skipping: Task<Void, Never>?

    // ---- how much data it uses ----
    private static let saverKey = "musicDataSaver"
    /// Settings, Music, Data saver: less on Wi-Fi too.
    var saver: Bool {
        get { UserDefaults.standard.bool(forKey: Self.saverKey) }
        set { UserDefaults.standard.set(newValue, forKey: Self.saverKey); data?.saver = newValue; settle(after: 0) }
    }
    /// The network now and what it means for the music; nil until iOS says, and the last one while there's none.
    private(set) var data: MusicData? { didSet { if data != oldValue { onData() } } }
    var onData: () -> Void = {}
    /// The network or Data saver changed and has settled: the voice socket's copy may need asking for again too.
    var onSettled: () -> Void = {}
    private var opened: MusicData?  // what the stream was asked for with
    private var settling: Task<Void, Never>?
    private let network = NWPathMonitor()

    init() {
        network.pathUpdateHandler = { [weak self] path in Task { @MainActor in self?.networkChanged(path) } }
        network.start(queue: .main)
    }

    deinit { network.cancel() }

    private func networkChanged(_ path: NWPath) {
        guard let now = MusicData(path, saver: saver) else { return }  // offline: the stream ends by itself and is tried again
        data = now
        settle(after: 1)  // leaving the house it can go back and forth a few times
    }

    /// The stream again, if the one that's open no longer fits.
    private func settle(after seconds: Double) {
        settling?.cancel()
        settling = Task { [weak self] in
            if seconds > 0 { try? await Task.sleep(for: .seconds(seconds)) }
            guard !Task.isCancelled, let self else { return }
            self.onSettled()
            guard self.on, let now = self.data else { return }
            if let opened = self.opened, !now.reopens(from: opened) { return }
            VoiceLog.write("music: \(now.link.rawValue)\(now.metered ? ", metered" : "")\(now.saver ? ", data saver" : ""): opening it again")
            self.failures = 0
            self.load()
        }
    }

    func start(server: URL, headers: [String: String]) {
        stop()
        on = true
        startedAt = Date()
        restarts = 0
        source = (server, headers)
        AudioHold.shared.listen("music") { [weak self] taken in
            self?.live?.pause(taken)
            if !taken { self?.resume() }
        }
        load()
        watch = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(1))
                guard !Task.isCancelled else { return }
                self?.check()
            }
        }
    }

    /// Playing again now, if it's on: voice mode took or let go of the audio, a call ended.
    func resume() {
        guard on, !AudioHold.shared.held else { return }
        live?.pause(false)
        if player?.timeControlStatus == .paused { player?.play() }
    }

    func hush(_ quiet: Bool) {
        if quiet, mixed { return setEnded() }  // (staying silent would mute the start of his next set)
        hushedAt = quiet ? Date() : nil
        setVolume()
    }

    /// Music plays again on the Mac, however it was started (her, another device): be heard.
    func macIsPlaying() {
        if let hushedAt, -hushedAt.timeIntervalSinceNow > 4 { hush(false) }
    }

    /// He tapped next, previous or a place in the song: the old one stops now, not when the stream gets there.
    func skip() {
        guard on, !mixed else { return }
        comeBack(after: 5)  // whatever happens to the command
    }

    /// He ended the set: silent now, and only for as long as its last seconds are still on their way.
    func setEnded() {
        guard on else { return }
        comeBack(after: 4)
    }

    /// How long after the Mac this iPhone is heard, about: what's waiting here, the encoder, and the headphones' own delay.
    /// The DJ page's beat goes by it. nil while nothing plays here.
    var late: Double? {
        guard on, state == "playing" || viaVoice else { return nil }
        let waiting = viaVoice ? voiceAhead() + 0.2 : live.map { $0.lag + 0.05 } ?? 3
        return min(6, waiting + AVAudioSession.sharedInstance().outputLatency)
    }

    /// The Mac took it: what's still on its way is the old place, then it's heard again.
    func skipped() {
        guard skipping != nil else { return }
        comeBack(after: viaVoice ? voiceAhead() + 0.35 : live.map { min(3, $0.buffered) + 0.25 } ?? 2.5)
    }

    private func comeBack(after seconds: Double) {
        skipping?.cancel()
        skipping = Task { [weak self] in
            try? await Task.sleep(for: .seconds(seconds))
            guard !Task.isCancelled else { return }
            self?.skipping = nil
            self?.setVolume()
        }
        setVolume()
    }

    /// Music came over the voice socket: that's the one to hear.
    func heardViaVoice() {
        let first = viaVoiceAt == nil
        viaVoiceAt = Date()
        if first { VoiceLog.write("music: with her voice now"); setVolume() }
    }

    /// Voice mode closed or lost its connection: this stream again.
    func voiceGone() {
        guard viaVoiceAt != nil else { return }
        viaVoiceAt = nil
        VoiceLog.write("music: its own stream again")
        setVolume()
    }

    var viaVoice: Bool { viaVoiceAt != nil }
    var hushed: Bool { hushedAt != nil || skipping != nil }
    private var volume: Float { hushed || viaVoice ? 0 : 1 }

    /// What it's doing, for the core's log (NativeVoice's diag).
    var report: String { on ? state + (live == nil ? " (hls)" : " (live)") : "off" }

    private func setVolume() {
        onHush?(hushed)
        live?.fade(to: volume)
        player?.volume = volume
    }

    func stop() {
        on = false
        viaVoiceAt = nil
        hushedAt = nil
        skipping?.cancel(); skipping = nil
        watch?.cancel()
        watch = nil
        AudioHold.shared.unlisten("music")
        unload()
        source = nil
        opened = nil
        quiet = 0
        failures = 0
        last = ""
        onHush?(false)
    }

    private func unload() {
        live?.stop(); live = nil
        player?.pause(); player = nil
    }

    private func load() {
        guard let source else { return }
        unload()
        quiet = 0
        asked = Date()
        last = ""
        opened = data
        let query = (data ?? MusicData(link: .other, metered: false, saver: saver)).query
        if failures % 4 < 2 {
            VoiceLog.write("music: asking for \(query.last { $0.name == "kbps" }?.value ?? "the server's") kbps\(data.map { " on \($0.link.rawValue)" } ?? "")")
            var request = URLRequest(url: source.server.appending(path: "api/music/stream").appending(queryItems: query))
            source.headers.forEach { request.setValue($1, forHTTPHeaderField: $0) }  // the token or cookie
            let live = LiveMusic(request, volume: volume)
            live.log = { VoiceLog.write($0) }
            live.pause(AudioHold.shared.held)
            self.live = live
        } else {
            let url = source.server.appending(path: "api/music/hls/index.m3u8").appending(queryItems: query)
            let item = AVPlayerItem(asset: AVURLAsset(url: url, options: ["AVURLAssetHTTPHeaderFieldsKey": source.headers]))
            item.preferredForwardBufferDuration = 3
            let player = AVPlayer(playerItem: item)
            player.volume = volume
            self.player = player
            if !AudioHold.shared.held { player.play() }
        }
    }

    private var state: String {
        if let live { return live.state.rawValue }
        guard let player, let item = player.currentItem else { return "failed" }
        return item.status == .failed ? "failed" : player.timeControlStatus == .playing ? "playing"
            : player.timeControlStatus == .paused ? "paused" : "waiting"
    }

    private func check() {
        guard on else { return }
        if let at = viaVoiceAt, -at.timeIntervalSinceNow > 3 { voiceGone() }
        let state = state, held = AudioHold.shared.held
        if state != last {
            last = state
            let error = (player?.currentItem?.error as NSError?).map { ", \($0.domain) \($0.code)" } ?? ""
            let how = live.map { " (live, \(String(format: "%.1f", $0.buffered)) s behind, \(String(format: "%.1f", -asked.timeIntervalSinceNow)) s after asking)" } ?? " (HLS)"
            VoiceLog.write("music: \(state)\(how)\(error)\(held ? ", held by a call or another app" : "")")
        }
        if state == "playing" { quiet = 0; failures = 0; return }
        guard !held else { return }
        quiet += 1
        // Stuck, or fallen out of the stream: a fresh one, at now. One that keeps failing is asked for less and less
        // often (2, 4, 8, then every 15 s).
        let patience = state == "paused" ? 4 : state == "failed" ? min(15, 2 << min(failures, 3)) : live != nil ? 6 : 10
        if quiet >= patience {
            failures += 1
            restarts += 1
            VoiceLog.write("music: loading it again (\(state) for \(quiet) s)")
            load()
        } else if state == "paused" {
            player?.play()
        }
    }
}
