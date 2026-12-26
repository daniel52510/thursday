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
    private var stillListening = false  // the server went idle, but wants him to go on

    private var pageState = "idle", serverState = "idle"
    private var muted = false, stand = false, connected = false
    private var since: Date?
    private var opening = 0  // moves with every open and close: an open that was overtaken stops there
    private var conversationID: String?
    private var alarmSound = ""
    private var backupAlarms: Any?  // BackupAlarms (iOS 26)

    // "Hey THURSDAY" on this phone (the section further down).
    private static let wakeKey = "listenForWake"
    private let ear = WakeEar()
    private lazy var wakeLog = WakeLog(ear)
    private var listens = UserDefaults.standard.bool(forKey: NativeVoice.wakeKey)
    private var wakeState = "off" { didSet { if wakeState != oldValue { tellPageWake() } } }
    private var woken = false                // "Hey THURSDAY" opened this conversation: it closes by itself too
    private var pageJoined = false           // the page shows this conversation (not one started on the lock screen)
    private var joining = false              // the page is opening on it, and says "listening" until it's told what she's doing
    private var comingUp = false             // voice mode is starting its audio
    private var startWhenConnected = false
    private var keeping = false              // the ear keeps his words until the Mac listens
    private var keptFirst: Data?             // those words: they go up before the next mic frame
    private var calledAt = Date.distantPast
    private var giveUp: Task<Void, Never>?, wakeTick: Task<Void, Never>?
    private var cardWave = CardWave(), waveTimer: Timer?, waveOf = ""  // the bars on the card

    private static var current: NativeVoice?
    /// The one for this THURSDAY: the page's, and also there without a page, when a Shortcut starts the app unseen.
    static func shared(server: URL, token: String) -> NativeVoice {
        if let current, current.server == server, current.token == token { return current }
        if let old = current { old.close(); old.stopListening("another THURSDAY") }
        let made = NativeVoice(server: server, token: token)
        current = made
        return made
    }

    private init(server: URL, token: String) {
        self.server = server
        self.token = token
        super.init()
        let gate = gate, ear = ear
        audio.onFrame = { [weak self] frame in
            guard gate.open else { return ear.hear(frame) }  // not for the Mac: only this phone hears it
            Task { await self?.sendFrame(frame) }
        }
        ear.onWake = { [weak self] score in self?.woke(score) }
        NotificationCenter.default.addObserver(forName: UIApplication.didBecomeActiveNotification, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.inFront() }
        }
        audio.onFirstPlayed = { [weak self] in self?.sendRaw(#"{"type":"playback_started"}"#) }
        audio.onDrained = { [weak self] in self?.sendRaw(#"{"type":"playback_ended","underruns":0,"dry_ms":0}"#) }
        volume.onChange = { [weak self] in self?.tellPagePhone() }
        phone.onSettled = { [weak self] in self?.routePhoneMusic() }
        phone.onData = { [weak self] in self?.tellPageData() }
        phone.onHush = { [weak self] on in self?.audio.musicHushed = on }
        phone.voiceAhead = { [weak self] in self?.audio.musicAhead ?? 0 }
        audio.onReleased = { [weak self] in
            guard let self else { return }
            VoiceLog.write("audio: released; music on this iPhone \(self.phone.on ? "on, playing again" : "off")")
            self.phone.resume()
        }
        audio.onFailed = { [weak self] in
            guard let self else { return }
            if self.socket != nil { self.close(); self.audioFailed() }
            if self.listens { self.stopListening("no audio", state: "failed") }
        }
        // The Live Activity's Stop and Reply (ThursdayActivity's intents run here, in the app).
        VoiceIntents.handler = { [weak self] command in await self?.intent(command) }
    }

    private func intent(_ command: String) async {
        switch command {
        case "stop":
            audio.stopVoice()
            sendRaw(#"{"type":"interrupt"}"#)
        case "music-toggle" where phone.mixed || setTask != nil: await endSet()  // a card drawn before the set began
        case "music-next" where phone.mixed || setTask != nil: await skipInSet()
        case "set-end": await endSet()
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
        case "reply" where socket == nil && wakeState == "waiting":  // Talk on the card, instead of saying it
            ear.hold()
            called("the card")
        case "reply" where serverState == "idle" || serverState == "wake":
            startTurn(followUp: false)
            audio.cue("ping")
        default:
            break
        }
    }

    // ---- from the page ----

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String: Any], let cmd = body["cmd"] as? String else { return }
        switch cmd {
        case "open": pageJoined = true; Task { await open() }
        case "close": if pageJoined { close() }  // not a conversation that began on the lock screen since
        case "wake-listen": let on = body["on"] as? Bool ?? false; Task { await listen(on) }
        case "wake-state": tellPageWake()
        case "orbit-aside": Orbit.shared.reveal("the page has \((body["why"] as? String ?? "something").prefix(20))")
        case "orbit-look":
            Orbit.shared.look(ground: body["ground"] as? String ?? "", ink: body["ink"] as? String ?? "", night: body["night"] as? Bool ?? false)
        case "send": if let text = body["text"] as? String { outgoing(text) }
        case "state":
            pageState = body["state"] as? String ?? pageState
            updateGate()
            if keeping, connected, pageState == "wake" {  // it opened as a stand: that waits, but he has called her already
                woken = false
                emit(["kind": "message", "text": #"{"type":"wake"}"#])
            }
        case "muted":
            muted = body["on"] as? Bool ?? false
            if muted { Orbit.shared.reveal("muted") }
            updateGate()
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
        case "music-saver": phone.saver = body["on"] as? Bool ?? false; tellPageData()  // Settings, Music (MusicSettings)
        case "music-data": tellPageData()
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
        comingUp = true
        defer { if opening == mine { comingUp = false } }
        // The mic permission first, and waited for: starting the engine without it gave a mic with no format.
        guard await AVAudioApplication.requestRecordPermission() else {
            if opening == mine { emit(["kind": "mic-denied"]) }
            return
        }
        guard opening == mine else { return }  // closed while iOS was asking
        VoiceLog.write("audio: opening voice, music on this iPhone \(phone.on ? "on" : "off")")
        do { try await audio.start(woken: woken) } catch {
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
                guard let self, !self.resting, UIApplication.shared.applicationState == .active else { return }  // a waiting stand shows no sound
                self.emit(["kind": "level", "mic": self.audio.micLevel, "out": self.audio.outLevel])
            }
        }
        waveTimer?.invalidate()
        waveTimer = Timer.scheduledTimer(withTimeInterval: CardWave.every, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.wave() }
        }
        loadAlarmSound()
        startPolling()
    }

    /// The card's bars follow whoever talks. Only with the app behind: in front, the card isn't on screen.
    private func wave() {
        let who = live.state
        if who != waveOf { if ["listening", "speaking"].contains(waveOf) { logWave() }; waveOf = who; cardWave.reset() }
        guard ["listening", "speaking"].contains(who), UIApplication.shared.applicationState != .active,
              !UIAccessibility.isReduceMotionEnabled else { return }
        if let bars = cardWave.feed(who == "speaking" ? audio.outLevel : muted ? 0 : audio.micLevel) { live.wave(bars) }
    }

    private func logWave() {
        let done = live.wavesDone()
        guard done.count > 0 else { return }
        VoiceLog.write("card: \(waveOf), \(done.count) waves, slowest \(Int(done.slowest * 1000)) ms, loudest \(String(format: "%.2f", cardWave.peak))")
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
        tellPageWake()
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
        phone.mixed = now["dj"] as? Bool == true
        if phone.mixed, poll != nil, !notHisSet { followSet() }  // its card is ready before he locks the phone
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
        web?.evaluateJavaScript("window.__thursdayPhone && window.__thursdayPhone({ level: \(volume.level.map(String.init) ?? "null"), listening: \(phone.on) }); window.__phoneLate = \(phone.late.map { String(format: "%.2f", $0) } ?? "null")",
                                completionHandler: nil)
    }

    private func tellPageData() {
        let data = phone.data
        web?.evaluateJavaScript("window.__thursdayData && window.__thursdayData({ saver: \(phone.saver), saving: \(data?.kbps != nil), link: '\(data?.link.rawValue ?? "")' })",
                                completionHandler: nil)
    }

    /// "This iPhone" in the music sheet: played here (PhoneMusic), with THURSDAY's Live Activity as its controls.
    private func phoneMusic(_ on: Bool) async {
        guard on else {
            phone.stop()
            tellPagePhone()
            routePhoneMusic()
            if socket == nil {  // voice mode isn't open: nothing left to show
                poll?.cancel(); poll = nil
                if listens { live.stand(song: "", playing: false, art: "") } else { live.end() }
            }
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
        guard connected else { return }
        let ask = !phone.on ? #"{"type":"phone_music","on":false}"#
            : (phone.data ?? MusicData(link: .other, metered: false, saver: phone.saver)).socketAsk(raw: aacFails)
        guard ask != routed else { return }  // each one starts a new encoder on the Mac: a gap for nothing
        routed = ask
        aac.reset()
        sendRaw(ask)
        if phone.on { VoiceLog.write("music: with her voice, asking for \(aacFails ? "raw sound" : phone.data?.kbps == nil ? "64 kbps" : "48 kbps")") }
    }
    private var routed = ""  // what this connection was last asked for
    private let aac = AacMusic()
    private var aacFails = false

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

    // ---- a DJ set on the card (DJ mode, 2026-12-26) ----

    private var setTask: Task<Void, Never>?
    private var notHisSet = false  // the server keeps DJ mode for its owner: to anyone else it's just music
    private var lastSet: DJSet?

    /// While a set plays, the card follows it closer than ordinary music: a mix is over in seconds.
    private func followSet(again: Bool = false) {
        guard again || setTask == nil else { return }
        setTask?.cancel()
        if !again { VoiceLog.write("card: a DJ set is on") }
        setTask = Task { [weak self] in
            var missed = 0
            while !Task.isCancelled, let wait = await self?.lookAtSet(&missed) { try? await Task.sleep(for: .seconds(wait)) }
            if !Task.isCancelled { self?.setTask = nil }
        }
    }

    /// Seconds until the next look, or nil when there's nothing left to follow.
    private func lookAtSet(_ missed: inout Int) async -> Double? {
        var req = URLRequest(url: server.appending(path: "api/dj"), timeoutInterval: 8)
        await authorize(&req)
        let answer = try? await URLSession.shared.data(for: req)
        guard !Task.isCancelled else { return nil }  // he ended or skipped it since
        guard poll != nil else {  // voice mode closed and nothing plays here: nobody keeps this current any more
            live.stand(song: "", playing: false, art: "", dj: false, next: "", mixing: false)
            return nil
        }
        let status = (answer?.1 as? HTTPURLResponse)?.statusCode ?? 0
        if [401, 403, 404].contains(status) {
            notHisSet = true
            await refreshStand()
            return nil
        }
        guard status == 200, let data = answer?.0, let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let set = DJSet(json) else {
            missed += 1
            return missed < 6 ? 5 : nil  // refreshStand picks it up again
        }
        missed = 0
        lastSet = set
        guard set.on else {
            VoiceLog.write("card: the DJ set is over\(set.error.isEmpty ? "" : ", last error: \(set.error.prefix(160))")")
            phone.mixed = false
            live.stand(dj: false, next: "", mixing: false)
            await refreshStand(noSet: true)
            return nil
        }
        phone.mixed = true
        phone.macIsPlaying()
        if set.title.isEmpty { live.stand(song: "", playing: false, art: "") } else { showSong(set.song, playing: true, art: set.art) }
        live.stand(dj: true, next: set.next, mixing: set.mixing)
        return set.lookAgain
    }

    private func endSet() async {
        setTask?.cancel(); setTask = nil
        VoiceLog.write("card: he ended the DJ set")
        phone.setEnded()
        phone.mixed = false
        live.stand(song: "", playing: false, art: "", dj: false, next: "", mixing: false)
        await post("api/dj/stop", [:])
        try? await Task.sleep(for: .milliseconds(700))
        await refreshStand()  // and if the Mac never got it, the set is back on the card
    }

    private func skipInSet() async {
        guard lastSet?.mixing != true else { return }  // the server would skip the song that's coming in, too
        await post("api/dj/skip", [:])
        try? await Task.sleep(for: .milliseconds(400))
        followSet(again: true)
    }

    private func showSong(_ song: String, playing: Bool, art address: String) {
        let cover = art.ready(address)
        live.stand(song: song, playing: playing, art: cover ?? "")
        guard cover == nil, live.running else { return }
        Task {  // the song shows at once, its cover when it's here
            let file = await art.fetch(address)
            if !file.isEmpty { live.stand(art: file) }
        }
    }

    private func refreshStand(noSet: Bool = false) async {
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
        if let now { phone.mixed = now["dj"] as? Bool == true }
        if phone.mixed, !noSet, !notHisSet {
            followSet()  // the song too: it changes while she mixes
        } else {
            setTask?.cancel(); setTask = nil
            live.stand(dj: false, next: "", mixing: false)
            if let now, now["connected"] as? Bool == true, let title = now["title"] as? String,
               now["playing"] as? Bool == true || phone.on {
                let artist = now["artist"] as? String ?? ""
                showSong(artist.isEmpty ? title : "\(title) · \(artist)", playing: now["playing"] as? Bool ?? false, art: now["art"] as? String ?? "")
            } else {
                live.stand(song: "", playing: false, art: "")
            }
        }
        if let timers = await getJSON("api/timers") { standChips(String(decoding: (try? JSONSerialization.data(withJSONObject: timers)) ?? Data(), as: UTF8.self)) }
        await WidgetLink.refresh()  // the widgets too, when what they show changed
        if phone.on || audio.musicFrames > 0 {  // how "This iPhone" is doing, readable from the Mac's log
            let report: [String: Any] = ["type": "diag", "step": "phone-music", "stream": phone.report, "restarts": phone.restarts,
                                         "via_voice": phone.viaVoice, "paused_here": phone.hushed, "frames": audio.musicFrames,
                                         "dropped": audio.musicDropped, "gain": audio.musicGain, "late": phone.late ?? -1]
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
        waveTimer?.invalidate(); waveTimer = nil
        logWave(); waveOf = ""; cardWave.reset()
        let socket = socket
        self.socket = nil
        connected = false
        comingUp = false
        pageJoined = false; woken = false; startWhenConnected = false
        Orbit.shared.hide()
        pageState = "idle"; serverState = "idle"
        forgetKept()
        phone.voiceGone()  // the stream again
        if #available(iOS 26.0, *) { backups.disarm() }  // he closed it: THURSDAY rings the speaker now, not this phone
        Task { await socket?.stop() }
        if wakeState == "waiting" || wakeState == "paused" {  // back to waiting for "Hey THURSDAY"
            audio.rest()
            live.update(state: wakeState, line: "", stand: false)
        } else {
            audio.stop()
            if !phone.on { live.end() } else { live.update(state: "idle", line: "") }
        }
        updateGate()
    }

    /// The paired token when there is one; otherwise the page's own login cookie (a typed address).
    private func request() async -> URLRequest {
        var parts = URLComponents(url: server.appending(path: "ws/voice"), resolvingAgainstBaseURL: false)!
        parts.scheme = server.scheme == "https" ? "wss" : "ws"
        if !token.isEmpty { parts.queryItems = [URLQueryItem(name: "token", value: token)] }
        var request = URLRequest(url: parts.url!)
        if token.isEmpty {
            let store = (web?.configuration.websiteDataStore ?? .default()).httpCookieStore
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
                if stand { audio.aboutToSpeak() }  // a stand hears him over the Mac's music, which plays here
                live.update(state: serverState == "idle" ? restingState : nil, stand: stand)
                updateGate()
                Task { await syncBackups() }
            case "start": conversationID = obj["conversation_id"] as? String ?? conversationID
            case "interrupt":
                audio.stopVoice()
                if serverState == "thinking" { serverState = "speaking" }  // he goes on talking: not the end of the conversation
            default: break
            }
        }
        sendRaw(text)
    }

    private func sendRaw(_ text: String) {
        guard let socket else { return }
        Task { await socket.send(text: text) }
    }

    private func startTurn(followUp: Bool) {
        var start: [String: Any] = ["type": "start", "chunked": true, "follow_up": followUp]
        if let conversationID { start["conversation_id"] = conversationID }
        if let data = try? JSONSerialization.data(withJSONObject: start) { sendRaw(String(decoding: data, as: UTF8.self)) }
    }

    private func sendFrame(_ frame: Data) async {
        if let first = keptFirst { keptFirst = nil; await socket?.send(frame: first) }
        await socket?.send(frame: frame)
    }

    // ---- from the server ----

    private func handle(_ event: VoiceSocket.Event) {
        switch event {
        case .connected:
            connected = true
            routed = ""
            serverState = "idle"
            emit(["kind": "open"])
            routePhoneMusic()
            if startWhenConnected { startWhenConnected = false; startTurn(followUp: false) }
            else if woken, !pageJoined { conversationOver() }  // it dropped in the middle, and the Mac's side of it is gone
            else { live.update(state: restingState) }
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
            serverState = "idle"
            live.update(state: "offline")  // it stayed on "Listening" (2026-12-25)
            phone.voiceGone()  // the stream carries on while it reconnects
            audio.stopVoice()
        case .text(let text):
            emit(["kind": "message", "text": text])
            stillListening = text.contains(#""again": true"#)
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
        case .audio(.aac(let piece)):
            let pcm = aac.feed(piece)
            if !pcm.isEmpty {
                audio.playMusic(pcm)
                if phone.on { phone.heardViaVoice() }
            } else if aac.failed, !aacFails {
                VoiceLog.write("music: AAC can't be read here, asking for the raw sound")
                aacFails = true
                routePhoneMusic()
            }
        }
        updateGate()
    }

    private func server(_ ev: ServerEvent) {
        switch ev {
        case .state(let next):
            let previous = serverState
            serverState = next.rawValue
            if next == .thinking || next == .speaking { audio.aboutToSpeak() }
            live.update(state: next == .idle ? restingState : next.rawValue)
            audio.duckMusic([.listening, .thinking, .speaking].contains(next) ? 0.15 : 1)  // the music under her and him, as the page does (MUSIC_DUCK)
            // In the background nobody's there to say "listen again" after her reply: a follow-up window, as the
            // page would open (on a stand, the server's wake word listens anyway).
            if next == .idle, previous == "speaking", !stand, !muted, UIApplication.shared.applicationState != .active {
                startTurn(followUp: true)
                serverState = "listening"
            } else if next == .idle, woken, previous == "listening" || previous == "thinking" {
                // A window with nothing for her, or his "thank you": the conversation "Hey THURSDAY" opened is over. A sound
                // without words (a laugh) isn't: the server says to listen again.
                if !stillListening { conversationOver() } else if UIApplication.shared.applicationState != .active { startTurn(followUp: true) }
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
        // While this phone listens for "Hey THURSDAY" itself, a waiting stand sends nothing either, and what the page last
        // said doesn't count while it's asleep (it would keep the mic open for as long as the phone is locked).
        let here = wakeState == "waiting", front = UIApplication.shared.applicationState == .active
        if keeping, connected, serverState == "listening" {
            keeping = false
            giveUp?.cancel()
            let words = ear.release()
            keptFirst = words.isEmpty ? nil : words
            VoiceLog.write("wake: she listens after \(Int(-calledAt.timeIntervalSinceNow * 1000)) ms, \(words.count / 32) ms of his words kept")
        }
        let live = ["listening", "thinking", "speaking"].contains(serverState) || (pageState == "listening" && (front || !here))
            || (!here && (pageState == "wake" || stand))
        gate.open = socket != nil && connected && !muted && live && !keeping
        ear.listen(here && !gate.open && !keeping && !comingUp && !(muted && socket != nil))
        let doing = keeping ? "listening" : pageJoined && !joining ? pageState : serverState  // the page knows how long she's still heard
        Orbit.shared.state = OrbitMotion.State(rawValue: doing) ?? .waiting
        onStateChange()
    }

    // ---- "Hey THURSDAY" on this phone (2026-12-25): WakeEar hears the mic while nobody talks, and nothing goes to the Mac ----

    /// What the card shows while nobody talks.
    private var restingState: String { stand ? "wake" : wakeState == "waiting" ? "waiting" : "idle" }

    struct CantListen: Error, CustomLocalizedStringResourceConvertible {
        var localizedStringResource: LocalizedStringResource
    }

    /// The Shortcuts action: also with the phone locked and the app closed (AudioRecordingIntent lets it use the mic).
    static func startListening() async throws {
        guard let known = current.map({ Credentials(server: $0.server, token: $0.token) }) ?? KeychainCredentialStore().load() else {
            throw CantListen(localizedStringResource: "Open THURSDAY once and connect it to your Mac first.")
        }
        let voice = shared(server: known.server, token: known.token)
        await voice.listen(true)
        if voice.wakeState == "denied" { throw CantListen(localizedStringResource: "THURSDAY needs the microphone. Turn it on in Settings.") }
        if voice.wakeState == "failed" { throw CantListen(localizedStringResource: "THURSDAY couldn’t get the microphone. Open the app to try again.") }
    }

    /// Whether the app's audio is this side's, or about to be (ThursdayApp leaves it alone then).
    static var hasAudio: Bool { UserDefaults.standard.bool(forKey: wakeKey) || current?.audio.running == true }

    func listen(_ on: Bool) async {
        listens = on
        UserDefaults.standard.set(on, forKey: Self.wakeKey)
        if on { await beginListening() } else { stopListening("turned off") }
    }

    private func beginListening() async {
        guard listens, wakeState != "starting" else { return }
        wakeState = "starting"
        guard await ear.load() else { wakeState = "failed"; return }
        let front = UIApplication.shared.applicationState == .active
        let allowed = AVAudioApplication.shared.recordPermission
        let asked = allowed == .undetermined && front ? await AVAudioApplication.requestRecordPermission() : allowed == .granted
        guard asked else { wakeState = "denied"; return }
        // The card first: a recording a Shortcut starts with the phone locked is only allowed with one.
        live.update(state: socket == nil ? "waiting" : nil)
        live.start(stand: stand)
        if socket == nil, !comingUp, !audio.running {
            do { try await audio.start(waiting: true) } catch {
                if !(error is CancellationError) {
                    VoiceLog.write("wake: no microphone: \(error)")
                    stopListening("no audio", state: "failed")
                    return
                }
            }
            phone.resume()  // switching to the mic can pause it
        }
        guard listens else { return stopListening("turned off") }
        AudioHold.shared.listen("wake") { [weak self] taken in  // a call, Siri, another app recording
            guard let self, ["waiting", "paused"].contains(self.wakeState) else { return }
            self.wakeState = taken ? "paused" : "waiting"
            if self.socket == nil { self.live.update(state: self.wakeState) }
            self.updateGate()
        }
        await AudioHold.shared.tryNow()  // iOS doesn't always say that a call is over
        guard listens else { return stopListening("turned off") }
        wakeState = AudioHold.shared.held ? "paused" : "waiting"
        wakeLog.start()
        wakeTick = wakeTick ?? Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(300))
                self?.live.touch()  // still here: a card that hasn't heard from the app says so by itself
            }
        }
        if socket == nil { live.update(state: wakeState) }
        updateGate()
    }

    private func stopListening(_ why: String, state: String = "off") {
        wakeState = state
        wakeTick?.cancel(); wakeTick = nil
        wakeLog.stop(why)
        AudioHold.shared.unlisten("wake")
        forgetKept()
        if socket == nil, !comingUp {
            // Lost while another app is in front: its sound is left alone.
            audio.stop(restore: UIApplication.shared.applicationState == .active)
            // Turned off: no card. The mic lost: the card says so, with a button to start again.
            if state == "off", !phone.on { live.end() } else { live.update(state: state == "off" ? "idle" : "paused", line: "") }
        }
        updateGate()
    }

    private func forgetKept() {
        keeping = false
        keptFirst = nil
        giveUp?.cancel()
        _ = ear.release()
    }

    private func woke(_ score: Float) {
        guard wakeState == "waiting", !keeping else { _ = ear.release(); return }
        called("heard, score \(String(format: "%.2f", score))")
    }

    /// He called her: a ping at once, then a conversation, in the page when it's in front of him and without it when not.
    private func called(_ how: String) {
        let front = UIApplication.shared.applicationState == .active
        VoiceLog.write("wake: \(how), app \(front ? "in front" : "behind"), voice \(socket == nil ? "closed" : connected ? "open" : "offline")\(stand ? ", stand" : "")")
        calledAt = Date()
        keeping = true
        giveUp?.cancel()
        giveUp = Task { [weak self] in
            try? await Task.sleep(for: .seconds(10))
            guard !Task.isCancelled else { return }
            self?.noAnswer()
        }
        updateGate()
        if socket != nil, stand, front, pageState == "wake" {  // as when the Mac hears it: the page pings and listens
            return emit(["kind": "message", "text": #"{"type":"wake"}"#])
        }
        audio.cue("ping")
        live.update(state: "listening", line: "")
        if socket != nil {
            if connected { startTurn(followUp: false) } else { startWhenConnected = true }
            return
        }
        woken = true
        if front { orbit() }
        guard front, let web else { return openAlone() }
        haptics.play("light")
        // As the Talk button: a new chat with voice mode open. The ping has been.
        web.evaluateJavaScript("""
        (() => {
          if (typeof V === "undefined" || typeof openVoiceLink !== "function" || !ME || V.open) return "no";
          document.querySelectorAll("dialog[open]").forEach((d) => d.close());
          openVoiceLink("#voice"); V.cue = false; return "opened";
        })()
        """) { [weak self] answer, _ in
            MainActor.assumeIsolated { if answer as? String != "opened" { self?.openAlone() } }
        }
    }

    /// Orbit over the page, at once: it doesn't wait for the page to open.
    private func orbit() {
        let orbit = Orbit.shared
        orbit.web = web
        orbit.sound = { [weak self] in (self?.audio.micLevel ?? 0, self?.audio.outLevel ?? 0) }
        orbit.join = { [weak self] in self?.joinPage() }
        orbit.show()
    }

    /// Without the page: the phone is locked, or the page isn't up.
    private func openAlone() {
        conversationID = nil
        stand = false; muted = false  // the page's, from last time
        startWhenConnected = true
        Task { await open() }
    }

    /// Ten seconds and the Mac isn't listening: the card says so for a while, and it waits again.
    private func noAnswer() {
        guard keeping else { return }
        VoiceLog.write("wake: the Mac didn't answer")
        startWhenConnected = false
        if woken { conversationOver() } else { forgetKept(); updateGate() }
        live.update(state: "offline")
        Task { [weak self] in
            try? await Task.sleep(for: .seconds(30))
            guard let self, self.socket == nil, ["waiting", "paused"].contains(self.wakeState) else { return }
            self.live.update(state: self.wakeState)
        }
    }

    private func conversationOver() {
        VoiceLog.write("wake: conversation over after \(Int(-calledAt.timeIntervalSinceNow)) s")
        if pageJoined { web?.evaluateJavaScript("typeof V !== 'undefined' && V.open && closeVoice()", completionHandler: nil) }
        close()
    }

    /// The app came to the front: listening again if iOS took it away meanwhile, and the page shows a conversation that
    /// began without it.
    private func inFront() {
        if listens {
            if ["off", "failed", "denied"].contains(wakeState) { Task { await beginListening() } } else { audio.nudge() }
        }
        guard socket != nil, !pageJoined, connected else { return }
        if woken, !muted { orbit() }
        joinPage()
    }

    private func joinPage() {
        guard socket != nil, !pageJoined, !joining, connected else { return }
        joining = true
        web?.evaluateJavaScript("typeof V !== 'undefined' && ME && !V.open && (newChat(), openVoice(), V.cue = false)", completionHandler: nil)
        Task { [weak self] in
            try? await Task.sleep(for: .milliseconds(400))
            guard let self else { return }
            defer { self.joining = false; self.updateGate() }
            guard self.pageJoined, self.socket != nil else { return }
            if let id = self.conversationID { self.emit(["kind": "message", "text": #"{"type":"conversation","id":"\#(id)","title":""}"#]) }
            self.emit(["kind": "message", "text": #"{"type":"state","state":"\#(self.serverState)"}"#])
            try? await Task.sleep(for: .milliseconds(200))  // it says so back
        }
    }

    private func tellPageWake() {
        web?.evaluateJavaScript("window.__thursdayWake && window.__thursdayWake({ on: \(listens), state: '\(wakeState)' })", completionHandler: nil)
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
