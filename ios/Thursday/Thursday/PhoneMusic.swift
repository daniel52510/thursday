import AVFoundation
import Foundation

/// "This iPhone" in the app (2026-12-24): the Mac's music played natively from its HLS stream (music.hls_touch).
/// Played by the page's <audio>, iOS treated it as ordinary media: StandBy and the lock screen showed the system's Now
/// Playing in front of THURSDAY's Live Activity. A plain AVPlayer doesn't publish to Now Playing, so THURSDAY's own
/// card (song, play/pause, next) is what shows.
@MainActor
final class PhoneMusic {
    private var player: AVPlayer?
    private(set) var on = false
    /// Silent but still connected (2026-12-24): paused here (the stream is seconds behind the Mac, so a pause the
    /// Mac takes kept playing 3-4 s), or voice mode open (the music comes with her voice then: NativeVoice).
    var pausedHere = false { didSet { applyVolume() } }
    var voiceOpen = false { didSet { applyVolume() } }

    private func applyVolume() { player?.volume = pausedHere || voiceOpen ? 0 : 1 }

    private var watchdog: Task<Void, Never>?
    private(set) var restarts = 0
    private var source: (server: URL, headers: [String: String])?

    func start(server: URL, headers: [String: String]) {
        stop()
        on = true
        restarts = 0
        source = (server, headers)
        load()
        // Not playing a few seconds in (a stream that never got going, a dropped one): start it again. A failed item
        // never says so on its own (only a stall mid-play does), and one stuck "waiting" never fails at all
        // (2026-12-24: a live offset iOS couldn't meet left it waiting for good, so the phone stayed silent).
        watchdog = Task { [weak self] in
            var quiet = 0
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(2))
                guard let self, self.on else { return }
                let playing = self.player?.timeControlStatus == .playing && self.player?.currentItem?.status == .readyToPlay
                quiet = playing ? 0 : quiet + 2
                if quiet >= 8 {
                    quiet = 0
                    self.restarts += 1
                    self.load()
                }
            }
        }
    }

    /// What it's doing, for the core's log (NativeVoice's diag): "playing", "waiting (reason)", "failed (error)".
    var report: String {
        guard on, let player else { return "off" }
        if let error = player.currentItem?.error { return "failed (\(error.localizedDescription))" }
        switch player.timeControlStatus {
        case .playing: return "playing"
        case .paused: return "paused"
        default: return "waiting (\(player.reasonForWaitingToPlay?.rawValue ?? "?"))"
        }
    }

    private func load() {
        guard let source else { return }
        player?.pause()
        // app=1: the app ducks its own copy, so the server leaves the Mac's volume alone for it (music.duck).
        let url = source.server.appending(path: "api/music/hls/index.m3u8").appending(queryItems: [URLQueryItem(name: "app", value: "1")])
        let asset = AVURLAsset(url: url, options: ["AVURLAssetHTTPHeaderFieldsKey": source.headers])  // the token or cookie
        let item = AVPlayerItem(asset: asset)
        item.preferredForwardBufferDuration = 3
        // iOS's own distance from live (three segments). A closer configuredTimeOffsetFromLive (2.5 s) never started
        // on a stream just begun: "Cannot get that close to live", waiting for good (2026-12-24).
        let player = AVPlayer(playerItem: item)
        player.automaticallyWaitsToMinimizeStalling = true
        self.player = player
        applyVolume()
        player.play()
    }

    func stop() {
        on = false
        pausedHere = false
        watchdog?.cancel()
        watchdog = nil
        player?.pause()
        player = nil
    }
}
