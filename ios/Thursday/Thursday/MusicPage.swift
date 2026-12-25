import Foundation

/// What the app adds to the page's music player (2026-12-24), so it feels like a phone's own:
/// - With music on this iPhone, the volume sliders show and move the phone's volume (PhoneVolume), not the Mac player's.
/// - Pause is heard at once (the stream runs a few seconds behind the Mac), and music for this phone starts by itself.
/// - Every tap shows at once and stays shown until the Mac has caught up (2026-12-25): the next song took up to 6 s to
///   appear, and an answer older than the tap put things back. Quick taps wait their turn instead of being dropped.
/// - Taps count: the page redraws its icons every second, and one redrawn under a finger lost the tap. Buttons are
///   bigger, and a second tap within 0.35 s is taken as the same one (0.16 s for next and previous).
/// - Sliders move from anywhere along them, by as far as the finger goes; a touch without a move changes nothing.
enum MusicPage {
    static let script = """
    (() => {
      if (typeof NP === "undefined" || typeof drawNowPlaying !== "function" || typeof npCommand !== "function") {
        window.webkit.messageHandlers.thursday.postMessage({ cmd: "page-note", text: "music page not recognised" });
        return;
      }
      const post = (m) => window.webkit.messageHandlers.thursday.postMessage(m);
      // In the app "This iPhone" is the app's player, whatever the page thinks (its NATIVE_MUSIC was off for a day,
      // 2026-12-25): the page's own took the phone's audio from the app, and his taps never got here.
      const inApp = true;
      if (inApp && typeof phoneListen === "function" && typeof PH !== "undefined") {
        if (PH.audio) { PH.audio.pause(); PH.audio.removeAttribute("src"); PH.audio.load(); }
        PH.want = false;
        phoneListen = () => post({ cmd: "phone-music", on: true });
        phoneStop = () => { PH.here = false; post({ cmd: "phone-music", on: false }); };
        phoneMeta = () => {};  // never the system's Now Playing: THURSDAY's own card shows
        if (typeof phoneHere === "function") phoneHere = (paused) => { PH.here = paused; post({ cmd: "phone-music-pause", paused }); };
      }
      const $id = (id) => document.getElementById(id);
      let level = null, listening = false, asked = 0, ownUntil = 0;
      const here = () => NP.st?.output === "phone";
      const now = () => performance.now();

      // ---- what he just did, shown at once ----
      // The Mac's player may be read once per 5 s, so an answer can be older than his tap: it put a like, a pause or the
      // last song back. Each tap's effect is held until a read made after the Mac took it (st.fresh_s says how old).
      const holds = {};               // a field of NP.st -> { value, cmd, settle }
      let song = null, note = null;   // the song he skipped to; a line under the title
      let seen = null, clock = null;  // the last answer; where the song stood when it was last drawn
      const over = (h, read) => h.cmd.done ? read > h.cmd.done + h.settle || now() - h.cmd.done > 9000 : now() - h.cmd.at > 15000;
      const place = () => clock ? clock.progress + (clock.playing ? (now() - clock.at) / 1000 : 0) : 0;
      const seconds = (d) => typeof d === "number" ? d : d ? String(d).split(":").reduce((sum, n) => sum * 60 + (+n || 0), 0) : null;

      const merge = () => {
        const st = NP.st;
        if (!st || st === seen) return;
        seen = st;
        if (!st.connected) return;
        const age = st.fresh_s || 0, read = NP.at - age * 1000;
        for (const key of Object.keys(holds)) {
          if (over(holds[key], key === "output" ? NP.at : read)) delete holds[key];
          else if (key !== "progress") st[key] = holds[key].value;
        }
        if (song && ((song.cmd.done && !song.from.has(st.title)) || over(song, read))) song = null;
        if (song) Object.assign(st, song.fields);
        if (note && over(note, read)) note = null;
        // The song's place: the read's age counts, and a small difference isn't worth a jump.
        const theirs = (st.progress || 0) + (st.playing ? age : 0);
        if (clock && clock.title === st.title && (song || holds.progress || Math.abs(theirs - place()) < 2)) st.progress = place();
        else st.progress = theirs;
        NP.at = now();
      };

      const showVolume = () => {
        if (!here() || level === null || NP.dragging) return;
        NP.st.volume = level;
        $id("npVol").value = level; $id("mvVol").value = level; $id("mvVolVal").textContent = `${level}%`; fillRange($id("mvVol"));
      };
      const draw = drawNowPlaying;
      drawNowPlaying = function () {
        merge();
        if (here() && level !== null) NP.st.volume = level;
        draw();
        if (NP.st) clock = { title: NP.st.title, progress: NP.st.progress || 0, at: NP.at, playing: NP.st.playing };
        showVolume();
        const state = $id("mvState");
        if (here() && listening && state.textContent === "Tap This iPhone to listen here") state.textContent = "";
        if (note?.until < now()) note = null;
        if (note) state.textContent = note.text;
        if (here() && NP.st.playing && !listening && Date.now() - asked > 3000) { asked = Date.now(); post({ cmd: "phone-follow" }); }
      };
      window.__thursdayPhone = (m) => {
        listening = m.listening;
        if (!NP.dragging && now() > ownUntil && m.level !== null) level = m.level;  // its echo of his own drag comes late: it moved the handle back
        showVolume();
      };

      // ---- sending it ----
      // The player takes two commands a second and drops the rest, so quick taps wait their turn here.
      const line = [];
      let sending = false, lastSent = -1e9, looking = 0;
      const look = () => {  // ask again until the Mac has caught up
        clearTimeout(looking);
        looking = setTimeout(async () => { await loadNowPlaying(); if (song || note || Object.keys(holds).length) look(); }, 800);
      };
      // Next, back or a new place in the song: this iPhone is silent from the tap until the new place gets here.
      const JUMPS = ["next", "previous", "play_index", "seek"];
      const jump = (action) => { if (here()) post({ cmd: "phone-music-control", action }); };
      const finish = (cmd, ok, problem) => {
        cmd.done = now();
        if (cmd.jump && !line.some((x) => x.cmd.jump)) jump("skipped");
        if (ok && here() && !listening) { asked = Date.now(); post({ cmd: "phone-follow" }); }  // starts here now, not at the next look
        if (!ok) {
          for (const key of Object.keys(holds)) if (holds[key].cmd === cmd) delete holds[key];
          if (song?.cmd === cmd) song = null;
          note = { text: problem, cmd, settle: Infinity, until: now() + 4000 };
          clock = null; loadNowPlaying();
        }
        look();
      };
      const pump = async () => {
        if (sending) return;
        sending = true;
        while (line.length) {
          const wait = line[0].body.action === "output" ? 0 : lastSent + 520 - now();
          if (wait > 0) { await new Promise((r) => setTimeout(r, wait)); continue; }
          const { body, cmd } = line.shift();
          if (body.action !== "output") lastSent = now();
          let ok = false;
          try {
            ok = (await api("/api/music/control", { method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify(body), signal: AbortSignal.timeout(8000) })).ok;
          } catch {}
          finish(cmd, ok, "Your Mac didn’t take that");
        }
        sending = false;
      };
      const KIND = { pause: "play", resume: "play", seek: "seek", set_volume: "volume", output: "output" };  // only the last counts
      const goTo = (item, cmd, rest) => {
        const st = NP.st;
        if (!st) return;
        const from = new Set([...(song?.from || []), st.title]);
        const fields = item ? { title: item.title, artist: item.artist || "", album: "", duration: seconds(item.duration), liked: false, playing: true,
          art: item.art ? item.art.replace(/=w\\d+-h\\d+/, "=w544-h544") : st.art, up_next: rest ?? st.up_next } : { playing: true };
        from.delete(fields.title);
        song = { fields, from, cmd, settle: 2500 };
        delete holds.playing; delete holds.liked;
        if (!st.playing && here()) post({ cmd: "phone-music-control", action: "resume" });
        Object.assign(st, fields, { progress: 0 }); NP.at = now();
        drawNowPlaying();
      };
      npCommand = async function (body) {
        const cmd = { at: now(), done: 0, jump: JUMPS.includes(body.action) }, st = NP.st, act = body.action;
        if (cmd.jump) jump("skip");
        const hold = (key, value, settle = 700) => { holds[key] = { value, cmd, settle }; };
        if (here() && ["pause", "resume"].includes(act)) post({ cmd: "phone-music-control", action: act });
        if (act === "pause" || act === "resume") { hold("playing", act === "resume"); hold("progress"); if (song) song.fields.playing = act === "resume"; }
        else if (act === "seek") hold("progress");
        else if (act === "set_volume") hold("volume", body.level);
        else if (act === "repeat") hold("repeat", body.repeat);
        else if (act === "output") hold("output", body.where, 400);
        else if (act === "like" && st) { hold("liked", st.liked); if (song) song.fields.liked = st.liked; }
        else if (act === "next") goTo(st?.up_next?.[0], cmd, st?.up_next?.slice(1));
        else if (act === "play_index") goTo(st?.up_next?.find((q) => q.index === body.index), cmd, st?.up_next?.filter((q) => q.index > body.index));
        else if (act === "previous") { goTo(null, cmd); note = { text: "Going back…", cmd, settle: 2500 }; }
        else if (act === "shuffle") note = { text: "Shuffling…", cmd, settle: 700 };
        if (act === "next" && !st?.up_next?.length) note = { text: "Skipping…", cmd, settle: 2500 };
        if (note?.cmd === cmd) drawNowPlaying();
        const same = KIND[act] ? line.findIndex((x) => KIND[x.body.action] === KIND[act]) : -1;
        if (same >= 0) line.splice(same, 1);
        line.push({ body, cmd });
        pump();
      };
      mbPlay = async function (it) {  // a song, album or mood he picked
        const cmd = { at: now(), done: 0, jump: true };
        jump("skip");
        if (it.kind === "song") goTo({ title: it.title, artist: it.subtitle, art: it.art }, cmd);
        note = { text: `Starting ${it.title}…`, cmd, settle: 2500 };
        NP.queueKey = "";
        drawNowPlaying();
        const ok = !!await mbPost("/api/music/play", { kind: it.kind, id: it.id, title: it.title });
        if (ok && note?.cmd === cmd && it.kind === "song") note = null;
        finish(cmd, ok, "YouTube Music didn’t take it");
      };

      let owed = 0;
      for (const type of ["input", "change"]) document.addEventListener(type, (e) => {
        const el = e.target;
        if ((el.id !== "mvVol" && el.id !== "npVol") || !here()) return;
        e.stopImmediatePropagation();
        NP.dragging = type === "input";
        ownUntil = now() + 900;
        level = +el.value;
        $id("mvVolVal").textContent = `${level}%`;
        if (el.id === "mvVol") fillRange(el);
        if (type === "change") { cancelAnimationFrame(owed); owed = 0; post({ cmd: "phone-volume", level }); }
        else owed ||= requestAnimationFrame(() => { owed = 0; post({ cmd: "phone-volume", level }); });  // once per frame is plenty
      }, true);

      const css = document.createElement("style");
      css.textContent = `
        #musicDialog button *, .np button *, .np-mini *, [data-np] button * { pointer-events: none; }
        dialog.music .mv-ctl { gap: 6px !important; }
        dialog.music .mv-ctl .icon-btn { width: 52px; height: 52px; }
        dialog.music .mv-ctl .mv-mode { width: 44px; height: 44px; }
        dialog.music .mv-ctl .mv-play { width: 64px; height: 64px; }
        dialog.music .mv-seg button { height: 44px; }
        .np .np-ctl .icon-btn { min-width: 44px; min-height: 44px; }
        [data-np] button { position: relative; }
        [data-np] button::after { content: ""; position: absolute; inset: -5px; }
        .thp-slide { touch-action: none; -webkit-user-select: none; user-select: none; -webkit-touch-callout: none; cursor: pointer; }
        .thp-slide input { pointer-events: none; }
        .mv-seekbox.thp-slide, .mv-vol.thp-slide { padding: 10px 0; margin: -4px 0; }
        .np-vol.thp-slide { padding: 12px 0; margin: -8px 0; }
        .slim::-webkit-slider-runnable-track { height: 6px; }
        .slim::-webkit-slider-thumb { width: 22px; height: 22px; margin-top: -8px; transform: scale(1); }
        .slim { height: 26px; }
        #mvVolVal { display: none; }  /* just the slider: he asked for no number */
        .slim::-webkit-slider-runnable-track { transition: height .15s ease-out; }
        .slim::-webkit-slider-thumb { transition: margin .15s ease-out; }
        .thp-slide.on .slim::-webkit-slider-runnable-track { height: 10px; }
        .thp-slide.on .slim::-webkit-slider-thumb { margin-top: -6px; }
        @media (hover: none) {  /* a tapped button kept its hover look until the next tap somewhere else */
          .mv-ctl .icon-btn:hover { background: none; }
          .mv-ctl .mv-play:hover { background: var(--inverse-bg); opacity: 1; }
        }`;
      document.head.append(css);

      let lastTap = null, lastAt = 0;
      document.addEventListener("click", (e) => {
        const b = e.target.closest?.("#musicDialog .mv-ctl button, .np-ctl button, .np-mini, [data-np] button");
        if (!b) return;
        const at = now(), skip = b.matches("#mvNext, #mvPrev, #npNext, #npPrev, .np-c-next, .np-c-prev");  // these he may tap quickly
        if (b === lastTap && at - lastAt < (skip ? 160 : 350)) { e.stopImmediatePropagation(); e.preventDefault(); return; }
        lastTap = b; lastAt = at;
      }, true);

      const slide = (el) => {
        const box = el.closest(".mv-seekbox, .mv-vol, .np-vol");
        if (!box) return;
        box.classList.add("thp-slide");
        let drag = null;
        const tell = (type) => el.dispatchEvent(new Event(type, { bubbles: true }));
        box.addEventListener("click", (e) => e.preventDefault());
        // The sheet under it closes by a drag down: a drag that starts on a slider is only the slider's.
        box.addEventListener("touchstart", (e) => e.stopPropagation(), { passive: true });
        box.addEventListener("pointerdown", (e) => {
          if (!e.isPrimary) return;
          drag = { id: e.pointerId, x: e.clientX, from: +el.value, moving: false, title: NP.st?.title };
        });
        box.addEventListener("pointermove", (e) => {
          if (!drag || e.pointerId !== drag.id) return;
          if (!drag.moving) {
            if (Math.abs(e.clientX - drag.x) < 4) return;
            drag.moving = true; drag.x = e.clientX; drag.from = +el.value;
            box.setPointerCapture(e.pointerId);
            box.classList.add("on");
          }
          const span = (+el.max || 0) - (+el.min || 0);
          el.value = drag.from + (e.clientX - drag.x) / Math.max(1, el.getBoundingClientRect().width) * span;
          tell("input");
        });
        const end = (e) => {
          if (!drag || e.pointerId !== drag.id) return;
          const { moving, title } = drag;
          drag = null;
          box.classList.remove("on");
          if (!moving) return;
          if (el.id === "mvSeek" && title !== NP.st?.title) { NP.seeking = false; drawNowPlaying(); return; }  // the next song began meanwhile
          tell("change");
        };
        box.addEventListener("pointerup", end);
        box.addEventListener("pointercancel", end);
      };
      for (const id of ["mvSeek", "mvVol", "npVol"]) slide($id(id));
      post({ cmd: "page-note", text: "music page ready" });
    })();
    """
}
