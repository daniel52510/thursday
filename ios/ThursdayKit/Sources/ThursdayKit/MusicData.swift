import Foundation
import Network

/// How much data "This iPhone" music may use (2026-12-26). The server sends 160 kbps unless it's asked for less: 96 on
/// cellular, on a hotspot and in iOS's Low Data Mode, and everywhere with Data saver on (43 MB an hour, not 72).
public struct MusicData: Equatable, Sendable {
    public enum Link: String, Sendable { case wifi = "Wi-Fi", cellular, wired, other }

    public static let saving = 96
    public var link: Link
    public var metered: Bool
    public var saver: Bool

    public init(link: Link, metered: Bool, saver: Bool) {
        self.link = link
        self.metered = metered
        self.saver = saver
    }

    /// Nil without a connection: nothing to ask over, and nothing to change yet.
    public init?(_ path: NWPath, saver: Bool) {
        guard path.status == .satisfied else { return nil }
        // Through a VPN the link itself can be "other"; iOS still says when what's under it is expensive.
        let link: Link = path.usesInterfaceType(.cellular) ? .cellular : path.usesInterfaceType(.wifi) ? .wifi
            : path.usesInterfaceType(.wiredEthernet) ? .wired : .other
        self.init(link: link, metered: path.isExpensive || path.isConstrained, saver: saver)
    }

    /// What to ask the server for; nil leaves it out, for the server's own.
    public var kbps: Int? { saver || metered || link == .cellular ? Self.saving : nil }

    /// The same music on the voice socket, while voice mode is open: AAC, about 22 or 29 MB an hour. `raw` is the old way,
    /// for when AAC can't be played here (173).
    public func socketAsk(raw: Bool = false) -> String {
        raw ? #"{"type":"phone_music","on":true}"# : #"{"type":"phone_music","on":true,"codec":"aac","kbps":\#(kbps == nil ? 64 : 48)}"#
    }

    /// A stream opened with `old` is opened again: another bitrate, or another network under it.
    public func reopens(from old: MusicData) -> Bool { link != old.link || kbps != old.kbps }

    /// app=1: the app lowers its own copy under her, so the server leaves the Mac's volume alone (music.duck).
    public var query: [URLQueryItem] {
        [URLQueryItem(name: "app", value: "1")] + (kbps.map { [URLQueryItem(name: "kbps", value: String($0))] } ?? [])
    }
}
