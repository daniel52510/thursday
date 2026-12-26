/// How voice mode moves (2026-12-24), added from the app:
/// - The planet grows out of the button he tapped and goes back into the voice button when he ends it.
/// - Changes blend: the state line and the mic button's icon fade over, the planet leans in and out a little with each
///   state, and turning grey (muted, an error) is a fade.
/// - He feels when she starts listening as voice mode opens, his mute and his interruption, and once when it can't start.
///   Not at every turn (it would buzz on a table), and never on the stand.
/// It only watches: voice mode opens as before and this follows, so nothing here is between his tap and the microphone.
/// Reduce Motion: no flight; the page's own rule stops the rest.
enum VoicePage {
    static let script = """
    (() => {
      const post = (m) => window.webkit.messageHandlers.thursday.postMessage(m);
      try {
        const feel = (kind) => { if (!V.stand) post({ cmd: "haptic", kind }); };
        const css = document.createElement("style");
        css.textContent = `
          #voice:not(.waiting)[data-state="thinking"] .vfig { transform: scale(.95); }
          #voice:not(.waiting)[data-state="speaking"] .vfig { transform: scale(1.03); }
          #voice:not(.waiting)[data-state="error"] .vfig { transform: scale(.92); }
          .thp-ghost { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; opacity: 0; }`;
        document.head.append(css);
        const move = (el, frames, ms, easing, more = {}) =>
          calm.matches ? null : el.animate(frames, { duration: ms, easing, ...more });

        // ---- opening and closing ----
        let from = null, open = vFig.classList.contains("open"), flying = [];
        document.addEventListener("click", (e) => {
          const b = e.target.closest?.("#voiceBtn, #voiceNav, #voiceTop");
          if (b) from = { box: (b.querySelector("svg") || b).getBoundingClientRect(), at: performance.now() };
        }, true);
        const seen = (r) => r && r.width > 0 && r.right > 0 && r.left < innerWidth && r.bottom > 0 && r.top < innerHeight;
        // The planet, as a transform of its canvas, sitting over a box on the page.
        const over = (box) => {
          const c = orb.cv, w = c.offsetWidth, h = c.offsetHeight, f = $("vfig").getBoundingClientRect();
          if (!w || !h) return null;
          const radius = typeof ORB_W === "undefined" ? Math.min(w / 4.6, h / 2.6) : Math.min(w / ORB_W, h / ORB_H), size = Math.max(22, Math.min(44, box.width));
          return `translate(${box.x + box.width / 2 - f.x - f.width / 2}px, ${box.y + box.height / 2 - f.y - f.height / 2}px) scale(${Math.min(1, size / 2 / radius)})`;
        };
        const settle = () => { for (const a of flying) a?.cancel(); flying = []; };
        const arrive = () => {
          settle();
          const box = from && performance.now() - from.at < 1000 && seen(from.box) ? from.box : null;
          from = null;
          const start = box && over(box);
          const grow = move(orb.cv, [{ transform: start || "scale(.86)" }, { transform: "none" }], start ? 480 : 320, "cubic-bezier(.2,.85,.25,1)");
          const rise = { fill: "backwards", delay: 90 };
          flying = [grow,
            move(document.querySelector("#voice .controls"), [{ opacity: 0, transform: "translateY(22px)" }, { opacity: 1, transform: "none" }], 320, "cubic-bezier(.2,.8,.2,1)", rise),
            move(document.querySelector("#voice .top"), [{ opacity: 0 }, { opacity: 1 }], 260, "ease-out", rise)];
          if (grow) grow.onfinish = () => sizeOrb();  // it measures the canvas as drawn: once more at full size
        };
        const leave = () => {
          settle();
          const box = [$("voiceBtn"), $("sendBtn")].map((b) => b.getBoundingClientRect()).find(seen), end = box && over(box);
          if (end) flying = [move(orb.cv, [{ transform: "none" }, { transform: end }], 290, "cubic-bezier(.4,0,.6,1)", { fill: "forwards" })];
          const mine = flying;
          setTimeout(() => { if (flying === mine) settle(); }, 360);  // out of sight by then
        };

        // ---- between states ----
        const ghost = document.createElement("canvas");
        ghost.className = "thp-ghost"; ghost.setAttribute("aria-hidden", "true");
        $("vfig").append(ghost);
        const blend = () => {  // the planet as it was, fading off the one that's now grey (or red again)
          if (!V.open || calm.matches || !orb.cv.width) return;
          ghost.width = orb.cv.width; ghost.height = orb.cv.height;
          ghost.getContext("2d").drawImage(orb.cv, 0, 0);
          ghost.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 320, easing: "ease-out" }).onfinish = () => { ghost.width = ghost.height = 0; };
        };
        let troubled = false;
        new MutationObserver((changes) => {
          const now = vFig.classList.contains("open");
          if (now !== open) { open = now; if (now) { troubled = false; arrive(); } else leave(); }
          const was = changes.find((c) => c.attributeName === "data-state")?.oldValue, is = vFig.dataset.state;
          if (was == null || was === is) return;
          if ((was === "error") !== (is === "error") && !V.muted) blend();
          if (is === "error" && open && !troubled) { troubled = true; feel("warning"); }  // once: it tries again every 2 s
        }).observe(vFig, { attributes: true, attributeFilter: ["class", "data-state"], attributeOldValue: true });

        let line = vState.textContent;
        new MutationObserver(() => {
          if (vState.textContent === line) return;
          line = vState.textContent;
          if (open) move(vState, [{ opacity: 0, transform: "translateY(3px)" }, { opacity: 1, transform: "none" }], 220, "ease-out");
        }).observe(vState, { childList: true, characterData: true, subtree: true });

        const icon = () => $("voiceOrbBtn").querySelector("use")?.getAttribute("href");
        const talk = syncTalk;
        syncTalk = function () {
          const was = icon(); talk();
          if (open && icon() !== was) move($("voiceOrbBtn").firstElementChild, [{ opacity: 0, transform: "scale(.7)" }, { opacity: 1, transform: "none" }], 180, "ease-out");
        };

        const next = setVoiceState, mute = setMuted, stop = interrupt;
        setVoiceState = function (state) {
          const starts = state === "listening" && V.cue === true;  // a conversation opening, not her next turn
          next(state);
          if (starts && V.state === "listening") feel("light");
        };
        setMuted = function (muted) { if (muted !== V.muted) { blend(); feel("light"); } mute(muted); };
        interrupt = function () { if (V.ws?.readyState === WebSocket.OPEN) feel("light"); stop(); };

        post({ cmd: "page-note", text: "voice ready" });
      } catch (err) { post({ cmd: "page-note", text: "voice failed: " + err.message }); }
    })();
    """
}
