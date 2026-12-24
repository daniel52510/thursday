import AVFoundation
import Foundation

/// "This iPhone" in the app (2026-12-24): the Mac's music played natively from its HLS stream (music.hls_touch).
/// Played by the page's <audio>, iOS treated it as ordinary media: StandBy and the lock screen showed the system's Now
/// Playing in front of THURSDAY's Live Activity. A plain AVPlayer doesn't publish to Now Playing, so THURSDAY's own
/// card (song, play/pause, next) is what shows.
@MainActor
final class PhoneMusic {
    private var player: AVPlayer?
    private var stalls: NSObjectProtocol?
    private(set) var on = false

    func start(server: URL, headers: [String: String]) {
        stop()
        on = true
        let url = server.appending(path: "api/music/hls/index.m3u8")
        let asset = AVURLAsset(url: url, options: ["AVURLAssetHTTPHeaderFieldsKey": headers])  // the token or cookie
        let item = AVPlayerItem(asset: asset)
        item.preferredForwardBufferDuration = 3
        let player = AVPlayer(playerItem: item)
        player.automaticallyWaitsToMinimizeStalling = true
        self.player = player
        // A dropped stream (Wi-Fi, the Mac restarting the segmenter) comes back by itself.
        stalls = NotificationCenter.default.addObserver(forName: .AVPlayerItemFailedToPlayToEndTime, object: item, queue: .main) {
            [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, self.on else { return }
                DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { self.start(server: server, headers: headers) }
            }
        }
        player.play()
    }

    func stop() {
        on = false
        player?.pause()
        player = nil
        if let stalls { NotificationCenter.default.removeObserver(stalls) }
        stalls = nil
    }
}
