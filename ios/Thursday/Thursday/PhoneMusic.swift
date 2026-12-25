import AVFoundation
import Foundation
import UIKit

/// "This iPhone" in the app: the Mac's music, played natively. As the page's <audio>, iOS treated it as ordinary media:
/// StandBy and the lock screen showed the system's Now Playing in front of THURSDAY's Live Activity. Played here it
/// doesn't publish to Now Playing, so THURSDAY's own card (song, play/pause, next) is what shows.
///
/// LiveMusic plays it, about half a second behind the Mac (2026-12-25). If that fails twice it's the HLS stream
/// (music.hls_touch, about 3 s behind) for the next two tries, and so on.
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
    private(set) var on = false
    /// Paused by him: silent at once, while the Mac's own pause is on its way here.
    private var hushedAt: Date?
    /// Skipping or moving in the song: silent from the tap until the new place gets here.
    private var skipping: Task<Void, Never>?

    func start(server: URL, headers: [String: String]) {
        stop()
        on = true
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
        hushedAt = quiet ? Date() : nil
        setVolume()
    }

    /// Music plays again on the Mac, however it was started (her, another device): be heard.
    func macIsPlaying() {
        if let hushedAt, -hushedAt.timeIntervalSinceNow > 4 { hush(false) }
    }

    /// He tapped next, previous or a place in the song: the old one stops now, not when the stream gets there.
    func skip() {
        guard on else { return }
        comeBack(after: 5)  // whatever happens to the command
    }

    /// The Mac took it: what's still on its way is the old place, then it's heard again.
    func skipped() {
        guard skipping != nil else { return }
        comeBack(after: live.map { min(3, $0.buffered) + 0.25 } ?? 2.5)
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

    private var volume: Float { hushedAt == nil && skipping == nil ? 1 : 0 }

    private func setVolume() {
        live?.fade(to: volume)
        player?.volume = volume
    }

    func stop() {
        on = false
        hushedAt = nil
        skipping?.cancel(); skipping = nil
        watch?.cancel()
        watch = nil
        AudioHold.shared.unlisten("music")
        unload()
        source = nil
        quiet = 0
        failures = 0
        last = ""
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
        if failures % 4 < 2 {
            var request = URLRequest(url: source.server.appending(path: "api/music/stream"))
            source.headers.forEach { request.setValue($1, forHTTPHeaderField: $0) }  // the token or cookie
            let live = LiveMusic(request, volume: volume)
            live.log = { VoiceLog.write($0) }
            live.pause(AudioHold.shared.held)
            self.live = live
        } else {
            let url = source.server.appending(path: "api/music/hls/index.m3u8")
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
            VoiceLog.write("music: loading it again (\(state) for \(quiet) s)")
            load()
        } else if state == "paused" {
            player?.play()
        }
    }
}
