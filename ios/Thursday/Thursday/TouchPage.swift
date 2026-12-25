/// How the page answers a finger (2026-12-24), added from the app:
/// - Haptics on the things that do something: send, play, voice, switches, a long press, a sheet about to close.
/// - A button looks pressed the moment a finger lands on it; the music ones are felt then too (2026-12-25).
/// - Sheets slide away and windows fade when they close (they vanished), by CSS alone: close() still closes at once for
///   the page's code. A tap outside closes them, a quick flick down too, and the dimming follows the finger.
/// - The menu opens and closes with a swipe that follows the finger.
/// - The buttons under a reply are 44 px (they were 30).
/// Reduce Motion: the page's own rule turns the animations off; swipes still follow the finger.
/// Runs after MusicPage, whose double-tap guard then also keeps a second haptic away.
enum TouchPage {
    static let script = """
    (() => {
      const post = (m) => window.webkit.messageHandlers.thursday.postMessage(m);
      try {
        const phone = matchMedia("(max-width: 800px)");

        // ---- haptics ----
        const feel = (kind) => post({ cmd: "haptic", kind });
        const FEEL = [
          ["medium", "#voiceBtn, #voiceNav, #voiceTop, #voiceEnd"],
          ["light", "#sendBtn, .suggestion, .mv-play, #mvPrev, #mvNext, .np-ctl button, .np-mini, [data-np] button, #mvLike, .mv-pin, " +
                    ".msg .actions button, .code-head button, #voiceCC, .thp-jump, .thp-err button, .thp-fail button"],
          ["selection", ".switch, .seg button, .mv-seg button, .mv-mode, #setTabs button, .modes button, .days button"],
        ];
        const kindOf = (e) => {
          const b = e.isTrusted && e.target.closest?.("button");
          return b && !b.disabled ? FEEL.find(([, sel]) => b.matches(sel))?.[0] : null;
        };
        // The music buttons answer as the finger lands, the others when the tap counts (they may be scrolled past).
        const NOW = ".mv-ctl button, .np-ctl button, .np-mini, [data-np] button, #mvLike, .mv-seg button";
        let felt = null, feltAt = 0;
        document.addEventListener("pointerdown", (e) => {
          const k = kindOf(e), b = k && e.target.closest("button");
          if (!k) return;
          if (!b.matches(NOW)) { post({ cmd: "haptic-ready", kind: k }); return; }
          if (b !== felt || e.timeStamp - feltAt > 160) feel(k);
          felt = b; feltAt = e.timeStamp;
        }, { capture: true, passive: true });
        document.addEventListener("click", (e) => { const k = kindOf(e); if (k && !e.target.closest("button").matches(NOW)) feel(k); }, true);

        // Every button looks pressed the moment it's touched, long enough to see on a quick tap.
        let pressed = null, pressedAt = 0, px = 0, py = 0;
        const letGo = () => { const b = pressed; pressed = null; if (b) setTimeout(() => { if (b !== pressed) b.classList.remove("thp-press"); }, Math.max(0, 110 - (performance.now() - pressedAt))); };
        document.addEventListener("pointerdown", (e) => {
          letGo();
          const b = e.target.closest?.("button, .mv-q, .suggestion");
          if (!b || b.disabled) return;
          pressed = b; pressedAt = performance.now(); px = e.clientX; py = e.clientY;
          b.classList.add("thp-press");
        }, { capture: true, passive: true });
        document.addEventListener("pointermove", (e) => { if (pressed && Math.hypot(e.clientX - px, e.clientY - py) > 12) letGo(); }, { capture: true, passive: true });
        for (const type of ["pointerup", "pointercancel"]) document.addEventListener(type, letGo, { capture: true, passive: true });
        try { navigator.vibrate = () => { feel("medium"); return true; }; } catch {}  // the page's long press asks for this; iOS has none

        // ---- looks ----
        const css = document.createElement("style");
        css.textContent = `
          .thp-dim { position: fixed; inset: 0; z-index: 60; background: rgba(10,9,7,.5); opacity: 0; pointer-events: none; transition: opacity .25s var(--ease); }
          body:has(dialog[open]) .thp-dim { opacity: var(--thp-dim, 1); }
          @supports (transition-behavior: allow-discrete) {
            dialog::backdrop { background: transparent; }
            dialog { position: fixed; inset: 0; z-index: 61; transition: opacity .2s var(--ease), display .2s allow-discrete; }
            dialog:not([open]) { opacity: 0; pointer-events: none; }
            @starting-style { dialog[open] { opacity: 0; } }
            @media (max-width: 800px) {
              dialog.alarms, dialog.settings { transition: none; }  /* opening is the page's own animation */
              dialog.alarms:not([open]), dialog.settings:not([open]) { opacity: 1; transform: translateY(100%);
                transition: transform .26s cubic-bezier(.3,0,.2,1), display .26s allow-discrete; }
              @starting-style { dialog.alarms[open], dialog.settings[open] { opacity: 1; } }
            }
          }
          @supports not (transition-behavior: allow-discrete) { .thp-dim { display: none; } }
          .thp-press { opacity: .55 !important; transition-duration: 0s !important; }
          .conv-menu { animation: thp-pop .14s ease-out; transform-origin: top right; }
          @keyframes thp-pop { from { opacity: 0; transform: scale(.94); } }
          @media (max-width: 800px) {
            .msg .actions { gap: 0; }
            .msg.assistant .actions { margin-left: -13px; }
            .msg.user .actions { margin-right: -10px; }
            .msg .actions .icon-btn { width: 44px; height: 44px; flex: none; }
            .msg .actions .icon-btn svg { width: 18px; height: 18px; }
            .msg .actions .meta { min-width: 0; overflow: hidden; text-overflow: ellipsis; margin-left: 4px; }
            .md pre .code-head { padding-top: 0; padding-bottom: 0; }
            .md pre .code-head button { min-height: 44px; min-width: 60px; }
            .att .rm { width: 28px; height: 28px; top: 2px; right: 2px; }
            #voice .ghost { width: 44px; height: 44px; }
            .icon-btn:active, .suggestion:active, .nav-btn:active, .voice-btn:active { transform: scale(.96); }
          }`;
        document.head.append(css);
        const dim = document.createElement("div");
        dim.className = "thp-dim";
        document.body.append(dim);

        // ---- windows ----
        for (const d of document.querySelectorAll("dialog")) {
          if (d.id === "loginDialog") continue;  // there's no way around signing in
          const sheet = d.matches(".alarms, .settings");
          let typed = false, down = false;
          d.addEventListener("input", (e) => { if (e.isTrusted && e.target.matches("textarea, input:not([type=range], [type=search], [type=checkbox])")) typed = true; });
          d.addEventListener("click", (e) => { if (e.target.closest("button")) typed = false; });
          d.addEventListener("close", () => { typed = false; dim.style.removeProperty("--thp-dim"); dim.style.transition = ""; });

          // A tap outside closes it. With the keyboard up it only puts that away; words he's typed are never thrown out.
          const outside = (e) => {
            if (e.target !== d) return false;
            const r = d.getBoundingClientRect();
            return e.clientY < r.top || e.clientY > r.bottom || e.clientX < r.left || e.clientX > r.right;
          };
          let field = false;
          d.addEventListener("pointerdown", (e) => { down = outside(e); field = d.contains(document.activeElement) && document.activeElement.matches("input, textarea, select"); });
          d.addEventListener("click", (e) => {
            if (!down || !outside(e)) return;
            down = false;
            if (field) { document.activeElement?.blur(); return; }
            if (!typed) d.close();
          });
          if (!sheet) continue;

          // The page drags the sheet (its transform); the dimming follows, and he feels when letting go will close it.
          let past = false;
          new MutationObserver(() => {
            const t = d.style.transform.match(/translateY\\(([\\d.]+)(px|%)\\)/), dragging = d.style.transition.startsWith("none");
            const share = t ? Math.min(1, t[1] / (t[2] === "%" ? 100 : Math.max(1, d.offsetHeight))) : 0;
            dim.style.transition = dragging ? "none" : "";
            dim.style.setProperty("--thp-dim", (1 - share).toFixed(3));
            const now = dragging && t?.[2] === "px" && t[1] > 110;
            if (now !== past) { past = now; if (dragging) feel("selection"); }
          }).observe(d, { attributes: true, attributeFilter: ["style"] });

          // A short quick flick down closes too (the page asks for 110 px).
          let track = [];
          d.addEventListener("touchstart", (e) => { track = [[e.timeStamp, e.touches[0].clientY]]; }, { passive: true });
          d.addEventListener("touchmove", (e) => { track.push([e.timeStamp, e.touches[0].clientY]); if (track.length > 5) track.shift(); }, { passive: true });
          d.addEventListener("touchend", (e) => {
            const at = d.style.transform.match(/translateY/) || /^transform/.test(d.style.transition);
            const [t0, y0] = track[0] || [0, 0], [, y1] = track.at(-1) || [0, 0], moved = y1 - y0;
            const speed = moved / Math.max(1, e.timeStamp - t0);
            if (!at || d.style.transform.includes("%") || moved < 24 || speed < 0.5) return;
            d.style.transition = d.style.transform = "";
            d.close();
          }, { passive: true });
        }

        // ---- the menu, by swipe ----
        const side = $("sidebar"), shade = $("scrim");
        let g = null;
        const sideways = (el) => {  // a code block, a table, the suggestions: their own sideways scroll comes first
          for (; el && el !== document.body; el = el.parentElement)
            if (el.scrollWidth > el.clientWidth + 1 && /auto|scroll/.test(getComputedStyle(el).overflowX)) return true;
          return false;
        };
        const place = (x) => { side.style.transform = `translateX(${x - g.w}px)`; shade.style.opacity = x / g.w; };
        const settle = (open) => {
          document.body.classList.toggle("nav-open", open);
          for (const n of [side, shade]) n.style.transition = n.style.transform = n.style.opacity = n.style.visibility = "";
          if (open !== g.open) feel("light");
          g = null;
        };
        document.addEventListener("touchstart", (e) => {
          if (g?.on) return settle(g.open);  // a second finger: as it was
          g = null;
          if (e.touches.length > 1 || !phone.matches || V.open || document.querySelector("dialog[open], .conv-menu")) return;
          const t = e.touches[0], open = document.body.classList.contains("nav-open");
          if (e.target.closest?.("input, textarea, select, .thp-slide, .np-bar") || String(getSelection())) return;
          if (!open && t.clientX > 24 && sideways(e.target)) return;
          g = { x: t.clientX, y: t.clientY, open, on: false, w: 0, track: [] };
        }, { passive: true });
        const move = (e) => {
          if (!g) return;
          const t = e.touches[0], dx = t.clientX - g.x, dy = t.clientY - g.y;
          if (!g.on) {
            if (Math.abs(dx) < 10 && Math.abs(dy) < 10) return;
            if (!e.cancelable || Math.abs(dx) < Math.abs(dy) * 1.5 || (g.open ? dx > 0 : dx < 0)) { g = null; return; }  // a scroll
            g.on = true; g.x = t.clientX; g.w = side.offsetWidth;
            if (!g.open) { document.activeElement?.blur(); convList.classList.remove("all"); side.scrollTop = 0; }
            side.style.transition = shade.style.transition = "none"; side.style.visibility = "visible";
          }
          e.preventDefault();
          g.at = Math.max(0, Math.min(g.w, (g.open ? g.w : 0) + t.clientX - g.x));
          g.track.push([e.timeStamp, t.clientX]); if (g.track.length > 5) g.track.shift();
          place(g.at);
        };
        for (const n of [document.querySelector("main"), side, shade]) n.addEventListener("touchmove", move, { passive: false });
        document.addEventListener("touchend", (e) => {
          if (!g?.on) { g = null; return; }
          const [t0, x0] = g.track[0], speed = (g.track.at(-1)[1] - x0) / Math.max(1, e.timeStamp - t0);
          settle(Math.abs(speed) > 0.35 ? speed > 0 : (g.at ?? 0) > g.w / 2);
        }, { passive: true });
        document.addEventListener("touchcancel", () => { if (g?.on) settle(g.open); g = null; }, { passive: true });

        post({ cmd: "page-note", text: "touch ready" });
      } catch (err) { post({ cmd: "page-note", text: "touch failed: " + err.message }); }
    })();
    """
}
