import AVFoundation
import Foundation
import ThursdayKit
import UIKit
import WebKit

/// Voice mode, native underneath the page (phase 2a, 2026-12-24). The page keeps drawing voice mode (the planet,
/// captions, the stand); in the app it doesn't open its own mic or socket (static/index.html, NATIVE). It posts
/// commands here ("thursday" message handler) and gets the server's messages, her reply's timing and the levels back
/// through window.__thursdayNative. The connection, the mic and all the sound live here, so a conversation, the
/// stand and an alarm keep working with the screen locked, when the page is asleep. While the app is in the
/// background and nobody's there to say "listen again", this side does it (a follow-up window after her reply).
@MainActor
final class NativeVoice: NSObject, WKScriptMessageHandler {
    weak var web: WKWebView?
    private let server: URL
    private let token: String
    private var socket: VoiceSocket?
    private var events: Task<Void, Never>?
    private var levels: Timer?
    private var poll: Task<Void, Never>?
    private let audio = VoiceAudio()
    private let gate = Gate()
    private let live = LiveVoice()
    private let phone = PhoneMusic()
    private let art = MusicArt()
    let volume = PhoneVolume()
    private let haptics = Haptics()
    var onPageBuilt: (Bool) -> Void = { _ in }
    /// For the screen (OnCharger): whether voice mode is on, and whether it's a stand with nobody talking.
    var onStateChange: () -> Void = {}
    var isOpen: Bool { socket != nil }
    var resting: Bool { stand && pageState == "wake" && serverState == "idle" }
    private var follow: Task<Void, Never>?
    /// In the app, music plays on this iPhone unless he last chose Speaker or Mac here (kept across launches).
    private static let phoneKey = "musicOnThisPhone"
    private var wantsPhone: Bool { UserDefaults.standard.object(forKey: Self.phoneKey) as? Bool ?? true }
    private var following = false, offered = false

    private var pageState = "idle", serverState = "idle"
    private var muted = false, stand = false, connected = false
    private var since: Date?
    private var opening = 0  // moves with every open and close: an open that was overtaken stops there
    private var conversationID: String?
    private var alarmSound = ""
    private var backupAlarms: Any?  // BackupAlarms (iOS 26)

    init(server: URL, token: String) {
        self.server = server
        self.token = token
        super.init()
        let gate = gate
        audio.onFrame = { [weak self] frame in
            guard gate.open else { return }
            Task { await self?.sendFrame(frame) }
        }
        audio.onFirstPlayed = { [weak self] in self?.sendRaw(#"{"type":"playback_started"}"#) }
        audio.onDrained = { [weak self] in self?.sendRaw(#"{"type":"playback_ended","underruns":0,"dry_ms":0}"#) }
        volume.onChange = { [weak self] in self?.tellPagePhone() }
        phone.onHush = { [weak self] on in self?.audio.musicHushed = on }
        phone.voiceAhead = { [weak self] in self?.audio.musicAhead ?? 0 }
        audio.onReleased = { [weak self] in
            guard let self else { return }
            VoiceLog.write("audio: released; music on this iPhone \(self.phone.on ? "on, playing again" : "off")")
            self.phone.resume()
        }
        audio.onFailed = { [weak self] in
            self?.close()
            self?.audioFailed()
        }
        // The Live Activity's Stop and Reply (ThursdayActivity's intents run here, in the app).
        VoiceIntents.handler = { [weak self] command in await self?.intent(command) }
    }

    private func intent(_ command: String) async {
        switch command {
        case "stop":
            audio.stopVoice()
            sendRaw(#"{"type":"interrupt"}"#)
        case "music-toggle", "music-next":
            Task {
                let playing = await getJSON("api/music/now")?["playing"] as? Bool ?? false
                let action = command == "music-next" ? "next" : playing ? "pause" : "resume"
                if action == "next" { phone.skip() } else {  // at once, not when the Mac's answer comes round
                    phone.hush(action == "pause")
                    live.stand(playing: action == "resume")
                }
                await post("api/music/control", ["action": action])
                phone.skipped()
                try? await Task.sleep(for: .milliseconds(700))
                await refreshStand()
            }
        // Siri: this iPhone goes quiet (or is heard) at once; the Mac gets the command itself (MusicCommand).
        case "music-hush-pause": phone.hush(true)
        case "music-hush-resume": phone.hush(false)
        case "music-hush-undo": phone.hush(false)
        case "music-hush-next": phone.skip()
        case "music-changed":
            phone.skipped()
            if live.running { await refreshStand() }
        case "reply" where serverState == "idle" || serverState == "wake":
            var start: [String: Any] = ["type": "start", "chunked": true, "follow_up": false]
            if let conversationID { start["conversation_id"] = conversationID }
            if let data = try? JSONSerialization.data(withJSONObject: start) { sendRaw(String(decoding: data, as: UTF8.self)) }
            audio.cue("ping")
        default:
            break
        }
    }

    // ---- from the page ----

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String: Any], let cmd = body["cmd"] as? String else { return }
        switch cmd {
        case "open": Task { await open() }
        case "close": close()
        case "send": if let text = body["text"] as? String { outgoing(text) }
        case "state": pageState = body["state"] as? String ?? pageState; updateGate()
        case "muted": muted = body["on"] as? Bool ?? false; updateGate()
        case "stop-audio": audio.stopVoice()
        case "cue": audio.cue(body["name"] as? String ?? "")
        case "phone-music":
            let on = body["on"] as? Bool ?? false
            VoiceLog.write("music: This iPhone \(on ? "chosen" : "left")")
            UserDefaults.standard.set(on, forKey: Self.phoneKey)
            Task { await phoneMusic(on) }
        case "phone-follow": Task { await followMusic() }
        case "phone-music-control":
            switch body["action"] as? String {
            case "pause": phone.hush(true)
            case "resume": phone.hush(false)
            case "skip": phone.skip()
            case "skipped": phone.skipped()
            default: break
            }
        case "share": ShareSheet.show(body["text"] as? String ?? "", over: web?.window?.rootViewController)
        case "haptic": haptics.play(body["kind"] as? String ?? "")
        case "haptic-ready": haptics.ready(body["kind"] as? String ?? "")
        case "page-built": onPageBuilt(body["ok"] as? Bool ?? false)
        case "page-note": VoiceLog.write("page: \((body["text"] as? String ?? "").prefix(60))")
        case "phone-volume": if let level = body["level"] as? NSNumber { volume.set(level.intValue) }
        case "phone-music-pause": phone.hush(body["paused"] as? Bool ?? false)  // the page's own, silent at the tap
        default: break
        }
    }

    private func open() async {
        if socket != nil {
            if connected { emit(["kind": "open"]) }
            return
        }
        opening += 1
        let mine = opening
        // The mic permission first, and waited for: starting the engine without it gave a mic with no format.
        guard await AVAudioApplication.requestRecordPermission() else {
            if opening == mine { emit(["kind": "mic-denied"]) }
            return
        }
        guard opening == mine else { return }  // closed while iOS was asking
        VoiceLog.write("audio: opening voice, music on this iPhone \(phone.on ? "on" : "off")")
        do { try await audio.start() } catch {
            if opening == mine { audioFailed() }
            return
        }
        since = Date()
        phone.resume()  // switching to the mic can pause it
        guard opening == mine else { return }  // closed while the audio came up: close() has stopped it
        let voiceRequest = await request()
        guard opening == mine else { return }
        let socket = VoiceSocket(request: voiceRequest)
        self.socket = socket
        events = Task { [weak self] in
            for await event in socket.events { self?.handle(event) }
        }
        await socket.start()
        live.start(stand: stand)
        levels = Timer.scheduledTimer(withTimeInterval: 1.0 / 15, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, UIApplication.shared.applicationState == .active else { return }
                self.emit(["kind": "level", "mic": self.audio.micLevel, "out": self.audio.outLevel])
            }
        }
        loadAlarmSound()
        startPolling()
    }

    /// No sound from iOS: the page's socket closes, so it tries again in 2 s as for a lost connection, but says why.
    private func audioFailed() {
        emit(["kind": "close", "code": 4000])
        web?.evaluateJavaScript("V.open && figError('Audio didn\\'t start', 'iOS isn\\'t giving THURSDAY the sound yet. Trying again.')",
                                completionHandler: nil)
    }

    /// The alarm chip and the music line, also with the screen locked: each minute, every 15 s while music is on.
    private func startPolling() {
        guard poll == nil else { return }
        poll = Task { [weak self] in
            while !Task.isCancelled {
                await self?.refreshStand()
                let fast: Bool = await MainActor.run { self?.phone.on ?? false }
                try? await Task.sleep(for: .seconds(fast ? 15 : 60))
            }
        }
    }

    /// The server keeps "This iPhone" chosen when the app closes, but nothing played here until he chose another place
    /// and came back. While the app is in front and he had it on here: if music plays for the phone, play it.
    func pageLoaded() {
        tellPagePhone()
        guard follow == nil else { return }
        NotificationCenter.default.addObserver(forName: UIApplication.didBecomeActiveNotification, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated {
                self?.offered = false
                self?.tellPagePhone()
            }
        }
        follow = Task { [weak self] in
            while !Task.isCancelled {
                self?.tellPagePhone()
                await self?.followMusic()
                try? await Task.sleep(for: .seconds(5))
            }
        }
    }

    private func followMusic() async {
        guard wantsPhone, !following, UIApplication.shared.applicationState == .active else { return }
        following = true
        defer { following = false }
        guard let now = await getJSON("api/music/now"), let output = now["output"] as? String, wantsPhone else { return }
        let playing = now["playing"] as? Bool == true
        if output == "phone" {
            offered = true
            if playing, phone.on { phone.macIsPlaying() }
            if playing, !phone.on {
                VoiceLog.write("music: playing for the phone: starting it here")
                await phoneMusic(true)
            }
        } else if !playing, !offered {
            // The default, once each time the app comes to the front. Music already playing on a speaker stays there.
            offered = true
            VoiceLog.write("music: \(output) was chosen and quiet: This iPhone is the default")
            await post("api/music/control", ["action": "output", "where": "phone"])
        }
    }

    private func tellPagePhone() {
        // The phone's volume and whether it plays here: the page's sliders show it (MusicPage).
        web?.evaluateJavaScript("window.__thursdayPhone && window.__thursdayPhone({ level: \(volume.level.map(String.init) ?? "null"), listening: \(phone.on) })",
                                completionHandler: nil)
    }

    /// "This iPhone" in the music sheet: played here (PhoneMusic), with THURSDAY's Live Activity as its controls.
    private func phoneMusic(_ on: Bool) async {
        guard on else {
            phone.stop()
            tellPagePhone()
            routePhoneMusic()
            if socket == nil { live.end(); poll?.cancel(); poll = nil }  // voice mode isn't open: nothing left to show
            else { await refreshStand() }
            return
        }
        var headers: [String: String] = [:]
        if !token.isEmpty { headers["Authorization"] = "Bearer \(token)" }
        else if let cookie = await request().value(forHTTPHeaderField: "Cookie") { headers["Cookie"] = cookie }
        phone.start(server: server, headers: headers)
        tellPagePhone()
        routePhoneMusic()
        live.start(stand: stand)
        startPolling()
        await refreshStand()
    }

    @available(iOS 26.0, *)
    private var backups: BackupAlarms {
        if let made = backupAlarms as? BackupAlarms { return made }
        let made = BackupAlarms()
        backupAlarms = made
        return made
    }

    /// On the stand, his rings for the next day are backed by iOS alarms (BackupAlarms); off it, none. When THURSDAY
    /// can't be reached the ones already set stay: that's what they're for.
    private func syncBackups() async {
        guard #available(iOS 26.0, *) else { return }
        guard stand, socket != nil else { return backups.disarm() }
        guard let found = await getJSON("api/alarms/upcoming"), let list = found["rings"] as? [[String: Any]] else { return }
        let rings = list.compactMap { r -> BackupAlarms.Ring? in
            guard let id = r["id"] as? String, let at = r["at"] as? String, let date = WidgetSnapshot.date(at) else { return nil }
            return .init(key: "\(id)@\(at)", at: date, label: r["label"] as? String ?? "")
        }
        let sound = found["sound"] as? String ?? alarmSound
        if !sound.isEmpty, !AlarmSoundFile.exists(sound) { fetchAlarm(sound) }
        await backups.arm(rings, sound: sound)
    }

    /// "This iPhone" while voice mode is open comes over the voice socket and plays with her voice (2026-12-24): echo
    /// cancellation keeps it out of the mic (the stream played beside it, so the mic heard every song), and it ducks
    /// under her at once. The stream stays connected but silent, so closing voice mode brings it straight back.
    private func routePhoneMusic() {
        // The stream goes silent when that music really arrives (heardViaVoice), not before: a THURSDAY that doesn't know
        // the request yet would leave the phone silent.
        sendRaw(phone.on && connected ? #"{"type":"phone_music","on":true}"# : #"{"type":"phone_music","on":false}"#)
    }

    /// The widgets ask THURSDAY themselves with the same login (Shared/WidgetLink.swift).
    func shareWithWidgets() async {
        var req = URLRequest(url: server)
        await authorize(&req)
        for header in ["Authorization", "Cookie"] {
            if let value = req.value(forHTTPHeaderField: header) {
                WidgetLink.share(.init(server: server, header: header, value: value))
                break
            }
        }
        await WidgetLink.refresh()
    }

    private func post(_ path: String, _ body: [String: Any]) async {
        var req = URLRequest(url: server.appending(path: path))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        await authorize(&req)
        _ = try? await URLSession.shared.data(for: req)
    }

    /// Timers and her thought come over the socket; the next alarm and the music are asked for each minute.
    private func standChips(_ text: String) {
        guard text.hasPrefix("{\"type\": \"timers\"") || text.hasPrefix("{\"type\": \"thought\"") || text.contains("\"timers\"") || text.contains("\"thought\""),
              let obj = try? JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any] else { return }
        switch obj["type"] as? String {
        case "timers":
            let list = (obj["timers"] as? [[String: Any]] ?? []).compactMap { t -> ThursdayActivity.Countdown? in
                guard let ends = (t["ends"] as? NSNumber)?.doubleValue else { return nil }
                return .init(label: t["label"] as? String ?? "", ends: Date(timeIntervalSince1970: ends),
                             done: ((t["done"] as? NSNumber)?.doubleValue ?? 0) > 0)
            }
            live.stand(timers: list)
            Task { await WidgetLink.refresh() }
        case "thought":
            live.stand(thought: obj["on"] as? Bool ?? false)
        default:
            break
        }
    }

    private func refreshStand() async {
        if let next = await getJSON("api/alarms/next"), let at = next["at"] as? String,
           let date = ISO8601DateFormatter.flexible.date(from: at), date.timeIntervalSinceNow < 12 * 3600 {
            live.stand(alarm: date.formatted(Clock.format))
        } else {
            live.stand(alarm: "")
        }
        // The song while music plays, or while it's paused on this iPhone (so the card's play button stays).
        let now = await getJSON("api/music/now")
        if now?["playing"] as? Bool == true { phone.macIsPlaying() }  // resumed from elsewhere: sound back on
        if phone.on, let output = now?["output"] as? String, output != "phone", -phone.startedAt.timeIntervalSinceNow > 5 {  // moved off this iPhone (by voice)
            phone.stop()
            tellPagePhone()
            routePhoneMusic()
        }
        if let now, now["connected"] as? Bool == true, let title = now["title"] as? String,
           now["playing"] as? Bool == true || phone.on {
            let artist = now["artist"] as? String ?? ""
            let address = now["art"] as? String ?? "", cover = art.ready(address)
            live.stand(song: artist.isEmpty ? title : "\(title) · \(artist)", playing: now["playing"] as? Bool ?? false, art: cover ?? "")
            if cover == nil, live.running {  // the song shows at once, its cover when it's here
                Task {
                    let file = await art.fetch(address)
                    if !file.isEmpty { live.stand(art: file) }
                }
            }
        } else {
            live.stand(song: "", playing: false, art: "")
        }
        if let timers = await getJSON("api/timers") { standChips(String(decoding: (try? JSONSerialization.data(withJSONObject: timers)) ?? Data(), as: UTF8.self)) }
        await WidgetLink.refresh()  // the widgets too, when what they show changed
        if phone.on || audio.musicFrames > 0 {  // how "This iPhone" is doing, readable from the Mac's log
            let report: [String: Any] = ["type": "diag", "step": "phone-music", "stream": phone.report, "restarts": phone.restarts,
                                         "via_voice": phone.viaVoice, "paused_here": phone.hushed, "frames": audio.musicFrames,
                                         "dropped": audio.musicDropped, "gain": audio.musicGain]
            if let data = try? JSONSerialization.data(withJSONObject: report) { sendRaw(String(decoding: data, as: UTF8.self)) }
        }
        await syncBackups()
        // Today's next event, from the same answer the widgets show.
        if let s = WidgetLink.cache, let start = s.eventStart, start > .now, start.timeIntervalSinceNow < 12 * 3600 {
            live.stand(event: s.event, eventTime: s.eventTime)
        } else {
            live.stand(event: "", eventTime: "")
        }
    }

    private func getJSON(_ path: String) async -> [String: Any]? {
        var req = URLRequest(url: server.appending(path: path))
        await authorize(&req)
        guard let (data, response) = try? await URLSession.shared.data(for: req),
              (response as? HTTPURLResponse)?.statusCode == 200 else { return nil }
        return try? JSONSerialization.jsonObject(with: data) as? [String: Any]
    }

    private func close() {
        opening += 1
        if let since { VoiceLog.write("audio: closing voice after \(Int(-since.timeIntervalSinceNow)) s, mic \(audio.micReport)") }
        since = nil
        events?.cancel()
        if !phone.on { poll?.cancel(); poll = nil }  // music on this iPhone keeps its card going
        levels?.invalidate()
        let socket = socket
        self.socket = nil
        connected = false
        phone.voiceGone()  // the stream again
        if #available(iOS 26.0, *) { backups.disarm() }  // he closed it: THURSDAY rings the speaker now, not this phone
        Task { await socket?.stop() }
        audio.stop()
        if !phone.on { live.end() }
        updateGate()
    }

    /// The paired token when there is one; otherwise the page's own login cookie (a typed address).
    private func request() async -> URLRequest {
        var parts = URLComponents(url: server.appending(path: "ws/voice"), resolvingAgainstBaseURL: false)!
        parts.scheme = server.scheme == "https" ? "wss" : "ws"
        if !token.isEmpty { parts.queryItems = [URLQueryItem(name: "token", value: token)] }
        var request = URLRequest(url: parts.url!)
        if token.isEmpty, let store = web?.configuration.websiteDataStore.httpCookieStore {
            let cookies = await store.allCookies().filter { server.host?.hasSuffix($0.domain.trimmingCharacters(in: ["."])) ?? false }
            HTTPCookie.requestHeaderFields(with: cookies).forEach { request.setValue($1, forHTTPHeaderField: $0) }
        }
        return request
    }

    /// The page's messages go to the server as they are; a few also tell this side what's going on.
    private func outgoing(_ text: String) {
        if let obj = try? JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any], let type = obj["type"] as? String {
            switch type {
            case "playback_started", "playback_ended": return  // this side plays her voice, so it says these
            case "stand":
                stand = obj["on"] as? Bool ?? false
                live.update(state: stand && serverState == "idle" ? "wake" : nil, stand: stand)
                updateGate()
                Task { await syncBackups() }
            case "start": conversationID = obj["conversation_id"] as? String ?? conversationID
            case "interrupt": audio.stopVoice()
            default: break
            }
        }
        sendRaw(text)
    }

    private func sendRaw(_ text: String) {
        guard let socket else { return }
        Task { await socket.send(text: text) }
    }

    private func sendFrame(_ frame: Data) async {
        await socket?.send(frame: frame)
    }

    // ---- from the server ----

    private func handle(_ event: VoiceSocket.Event) {
        switch event {
        case .connected:
            connected = true
            serverState = "idle"
            emit(["kind": "open"])
            routePhoneMusic()
            // The server's log gets the native mic's state, so "the mic isn't working" can be read from the Mac.
            Task { [weak self] in
                try? await Task.sleep(for: .seconds(5))
                guard let self else { return }
                let report = ["type": "diag", "step": "native-mic", "mic": self.audio.micReport, "gate": self.gate.open ? "open" : "closed",
                              "state": self.serverState, "page": self.pageState, "stand": self.stand ? "on" : "off"]
                if let data = try? JSONSerialization.data(withJSONObject: report) { self.sendRaw(String(decoding: data, as: UTF8.self)) }
            }
        case .disconnected:
            if connected { emit(["kind": "close", "code": 1006]) }
            connected = false
            phone.voiceGone()  // the stream carries on while it reconnects
            audio.stopVoice()
        case .text(let text):
            emit(["kind": "message", "text": text])
            alarmCue(text)
            standChips(text)
        case .server(let ev):
            server(ev)
        case .audio(.voice(let wav)):
            if let piece = WAVPiece(wav) {
                let seconds = audio.playVoice(piece)
                if seconds > 0 { emit(["kind": "piece", "duration": seconds]) }
            }
        case .audio(.music(let pcm)):
            audio.playMusic(pcm)
            if phone.on { phone.heardViaVoice() }
        }
        updateGate()
    }

    private func server(_ ev: ServerEvent) {
        switch ev {
        case .state(let next):
            let previous = serverState
            serverState = next.rawValue
            live.update(state: next == .idle && stand ? "wake" : next.rawValue)
            audio.duckMusic([.listening, .thinking, .speaking].contains(next) ? 0.15 : 1)  // the music under her and him, as the page does (MUSIC_DUCK)
            // In the background nobody's there to say "listen again" after her reply: a follow-up window, as the
            // page would open (on a stand, the server's wake word listens anyway).
            if next == .idle, previous == "speaking", !stand, !muted, UIApplication.shared.applicationState != .active {
                var start: [String: Any] = ["type": "start", "chunked": true, "follow_up": true]
                if let conversationID { start["conversation_id"] = conversationID }
                if let data = try? JSONSerialization.data(withJSONObject: start) { sendRaw(String(decoding: data, as: UTF8.self)) }
                serverState = "listening"
            }
        case .caption(let text, _): live.update(line: text)    // her sentence, as she says it
        case .transcript(let text): live.update(line: text)    // his words, once heard
        case .audioEnd: audio.markEnd()
        case .bargeIn: audio.stopVoice()
        case .duck(let gain): audio.duckVoice(gain)  // her voice, not the music (it ducked the music, 2026-12-24)
        case .conversation(let id, _): conversationID = id
        default: break
        }
    }

    /// An alarm on this stand: his sound first (fetched ahead), then her words; anything else that speaks first: a ping.
    private func alarmCue(_ text: String) {
        guard text.contains(#""alarm""#), let obj = try? JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any],
              obj["type"] as? String == "alarm" else { return }
        if obj["alarm"] as? Bool == true, #available(iOS 26.0, *) { backups.rangHere() }  // she rang: no backup needed
        let sound = obj["sound"] as? String ?? alarmSound
        let gain = (obj["chime_gain"] as? NSNumber)?.doubleValue ?? 1
        if obj["alarm"] as? Bool == true, obj["cue"] as? String == "alarm", audio.hasAlarm(sound) {
            let seconds = audio.playAlarm(Data(), name: sound, gain: gain)
            if seconds > 0 { emit(["kind": "alarm-sound", "duration": seconds]); return }  // her captions wait for it
        }
        if UIApplication.shared.applicationState != .active { audio.cue("ping") }  // in front, the page pings itself
        if !sound.isEmpty, !audio.hasAlarm(sound) { fetchAlarm(sound) }
    }

    private func loadAlarmSound() {
        Task {
            var req = URLRequest(url: server.appending(path: "api/voice"))
            await authorize(&req)
            guard let (data, _) = try? await URLSession.shared.data(for: req),
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let name = obj["alarm_sound"] as? String else { return }
            alarmSound = name
            fetchAlarm(name)
        }
    }

    private func fetchAlarm(_ name: String) {
        guard name.allSatisfy(\.isLetter) else { return }
        Task {
            var req = URLRequest(url: server.appending(path: "assets/sounds/alarms/thursday-alarm-\(name).wav"))
            await authorize(&req)
            if let (data, _) = try? await URLSession.shared.data(for: req) {
                _ = audio.playAlarm(data, name: name, gain: 0)
                AlarmSoundFile.save(data, sound: name)  // the backup alarms ring with it too
            }
        }
    }

    func authorize(_ req: inout URLRequest) async {
        if !token.isEmpty { req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization"); return }
        let ws = await request()
        if let cookie = ws.value(forHTTPHeaderField: "Cookie") { req.setValue(cookie, forHTTPHeaderField: "Cookie") }
    }

    // ---- the mic: streams in the same states as the page's own (listening, thinking, speaking; waiting on a stand) ----

    private func updateGate() {
        let live = ["listening", "thinking", "speaking"].contains(serverState) || ["listening", "wake"].contains(pageState) || stand
        gate.open = socket != nil && connected && !muted && live
        onStateChange()
    }

    private func emit(_ object: [String: Any]) {
        guard let web, let data = try? JSONSerialization.data(withJSONObject: object),
              let json = String(data: data, encoding: .utf8) else { return }
        web.evaluateJavaScript("window.__thursdayNative && window.__thursdayNative(\(json))", completionHandler: nil)
    }
}

/// Whether mic frames go up, read from the audio thread.
final class Gate: @unchecked Sendable {
    private let lock = NSLock()
    private var value = false
    var open: Bool {
        get { lock.withLock { value } }
        set { lock.withLock { value = newValue } }
    }
}

extension ISO8601DateFormatter {
    /// The server's isoformat(): with or without fractional seconds.
    static let flexible: ISO8601DateFormatterBox = ISO8601DateFormatterBox()
}

struct ISO8601DateFormatterBox: @unchecked Sendable {
    private let plain = ISO8601DateFormatter()
    private let fractional: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()
    func date(from text: String) -> Date? { fractional.date(from: text) ?? plain.date(from: text) }
}
