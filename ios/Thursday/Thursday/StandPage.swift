/// The stand, "Horizon" (2026-12-25), added from the app: her planet rises along the bottom edge of the screen and
/// ripples as she talks, the clock stands over it, and her moon marks what's next.
/// - Waiting: the clock, the date, and up to two moons with a name each: a timer, her thought, the alarm, the next event.
/// - Talking: the moon comes down over the planet; his words, then hers, are the only thing on screen.
/// - Music: the cover, the song and the clock; the moon runs along the planet's edge with the song.
/// - The alarm: the sky warms over its last ten minutes and is full daylight while it rings.
/// - A dark room (the page's night look): black, a thin line for the planet, everything in red.
/// - Resting: after a quiet minute the picture goes black with softer words and a thin line for the planet, and nothing is
///   drawn between changes, so it can stay on day and night. A touch, "Hey THURSDAY", an alarm or a timer brings it back.
/// The buttons show for a few seconds after a touch. All that worked on the old stand is the page's own and still is:
/// this restyles it and replaces the drawing (drawOrb) while the stand is on. At rest nothing is drawn at all.
enum StandPage {
    static let script = """
    (() => {
      const post = (m) => window.webkit.messageHandlers.thursday.postMessage(m);
      try {
        const css = document.createElement("style");
        css.textContent = `
          #voice.hz { --bg: #12110E; --text: #F0ECE3; --text-body: #D6D1C5; --text-muted: #A8A396; --text-faint: #8C877C; --deep: #0A0907;
            --soft: #2A2822; --soft-2: #37342D; --rule: #2E2C26; --inverse-bg: #F0ECE3; --inverse-text: #12110E; --signal: #E8453A;
            --signal-text: #FF5A47; --band: #B8301F; --hz-line: #45423A; color-scheme: dark; color: var(--text); background: var(--bg);
            display: block; padding: 0; overflow: hidden; -webkit-user-select: none; user-select: none; }
          :root[data-night] #voice.hz { --bg: #000; --text: #D0503F; --text-body: #D0503F; --text-muted: #D0503F; --text-faint: #D0503F;
            --soft: #1E0C09; --soft-2: #2A110D; --deep: #0D0504; --inverse-bg: #B8432F; --inverse-text: #000; --signal: #B8432F; --signal-text: #D0503F; }
          #voice.hz { transition: opacity .3s var(--ease), background-color 1.2s linear; }
          #voice.hz #standClock, #voice.hz .hz-moons { transition: opacity 1.2s linear; }
          #voice.hz.hz-rest { --bg: #000; }
          #voice.hz.hz-rest #standClock, #voice.hz.hz-rest .hz-moons { opacity: .62; }
          #voice.hz.hz-day { --bg: #F5B43C; --text: #16150F; --text-body: #16150F; --text-muted: #16150F; --text-faint: #16150F;
            --inverse-bg: #16150F; --inverse-text: #F3F0E8; --signal: #E8453A; --band: #B8301F; --soft: #16150F; }
          :root[data-night] #voice.hz svg, :root[data-night] #voice.hz canvas { filter: none; }
          #voice.hz::before { z-index: 0; transition: opacity 2s linear;
            background: radial-gradient(ellipse 85% 100% at 50% 108%, rgba(245, 180, 60, .75), rgba(240, 122, 43, .34) 45%, transparent 85%); }
          #voice.hz.hz-day::before { opacity: 0; }
          .hz-sky, .hz-moons, .hz-now { display: none; }
          #voice.hz .hz-sky, #voice.hz .stage { transform: translate(var(--hz-dx, 0px), var(--hz-dy, 0px)) scale(1.02); transition: transform 5s ease-in-out; }  /* never quite still: see drift */
          #voice.hz .hz-sky { display: block; position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; }
          #voice.hz .stage { position: absolute; inset: 0; display: block; }
          #voice.hz .stage > * { position: absolute; margin: 0; }

          /* the planet takes the tap, wherever it's drawn */
          #voice.hz .vfig { display: block; left: 0; right: 0; top: var(--hz-top); bottom: 0; width: 100%; aspect-ratio: auto; border-radius: 0;
            opacity: 1; transform: none; animation: none; }
          #voice.hz .vfig canvas { visibility: hidden; }
          #voice.hz .vfig::after { display: none; }

          /* the clock */
          #voice.hz #standClock { display: none; left: 0; right: 0; top: var(--hz-sky); height: calc(var(--hz-top) - var(--hz-sky)); text-align: center; }
          #voice.hz.waiting #standClock, #voice.hz.hz-day #standClock { display: flex; flex-direction: column; align-items: center; justify-content: center; }
          #voice.hz.hz-day #standClock > * { display: none; }
          #voice.hz.hz-day #standClock > .t { display: block; }
          #voice.hz #standClock .t { font: 400 var(--hz-clock)/.92 var(--serif); letter-spacing: -.035em; margin: 0; color: var(--text); font-variant-numeric: lining-nums; }
          #voice.hz #standClock .d { display: block; transition: opacity .25s; margin-top: 14px; font: 400 17px/24px var(--sans); color: var(--text-muted); }
          #voice.hz.hz-asking #standClock .d, #voice.hz.hz-music #standClock .d, #voice.hz.has-brief #standClock .d { display: none; }

          /* what's next */
          #voice.hz.waiting .hz-moons { display: block; }
          .hz-moon { position: absolute; transform: translateX(-50%); min-width: 88px; min-height: 64px; padding: 28px 6px 6px; text-align: center;
            font: 400 15px/21px var(--sans); color: var(--text-muted); font-variant-numeric: tabular-nums; }
          .hz-moon b { display: block; font-weight: 400; max-width: 112px; margin: 0 auto; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
          .hz-moon span { display: block; color: var(--text); white-space: nowrap; }
          #voice.hz .alarm-chip { background: none; padding: 0; margin-top: 10px; gap: 10px; height: auto; font-size: 15px; }
          #voice.hz .alarm-chip:not(:has(button)) { display: none; }
          #voice.hz .alarm-chip button, #voice.hz .tm-btns button { height: 44px; padding: 0 18px; border-radius: 22px; font-size: 15px; margin: 0; }
          #voice.hz .timers { display: none; margin-top: 10px; }
          #voice.hz .timers:has(.tm-btns) { display: flex; }
          #voice.hz .tm-ring, #voice.hz .tm-card { display: none; }

          /* the morning card */
          #voice.hz .brief { margin: 16px 0 0; width: min(350px, calc(100vw - 48px)); background: none; padding: 0; gap: 12px; }
          #voice.hz .brief .rows { font-size: 15px; gap: 6px 14px; }
          #voice.hz .brief .foot { border: 0; padding: 0; gap: 10px; }
          #voice.hz .brief .foot p { font: 400 19px/1.3 var(--serif); }
          #voice.hz .brief button { width: 44px; height: 44px; }
          #voice.hz .brief .close { background: color-mix(in srgb, var(--text) 10%, transparent); }

          /* music */
          #voice.hz #standClock .np-card { display: none; }
          #voice.hz.hz-music.waiting #standClock .np-card { display: grid; background: none; border-radius: 0; padding: 0; margin: 0; overflow: visible; }
          #voice.hz .np-card .np-c-bar { display: none; }
          #voice.hz .np-card .np-c-meta b { font: 400 var(--hz-song)/1.12 var(--serif); letter-spacing: -.015em; white-space: normal; display: -webkit-box;
            -webkit-line-clamp: 2; -webkit-box-orient: vertical; padding-bottom: .06em; }
          #voice.hz .np-card .np-c-meta span { font: 400 17px/1.4 var(--sans); margin-top: 4px; }
          #voice.hz .np-card button { width: 52px; height: 52px; background: color-mix(in srgb, var(--text) 13%, transparent); }
          #voice.hz .np-card .np-c-play { background: var(--text); color: var(--bg); }
          #voice.hz .np-card button svg { width: 22px; height: 22px; }
          #voice.hz .np-c-art { width: 100%; height: auto; aspect-ratio: 1; border-radius: 14px; }
          :root[data-night] #voice.hz .np-c-art { filter: brightness(.45) saturate(.6); }

          /* music while they talk: small, by the time */
          #voice.hz.hz-music:not(.waiting):not(.cooking) #standClock { display: block; height: auto; transition: opacity .25s; }
          #voice.hz.hz-music:not(.waiting) #standClock .np-card { display: flex; background: none; padding: 0; margin: 0; gap: 10px; width: 230px; border-radius: 0; }
          #voice.hz.hz-music:not(.waiting) .np-c-prev, #voice.hz.hz-music:not(.waiting) .np-c-next { display: none; }
          #voice.hz.hz-music:not(.waiting) .np-c-art { width: 40px; height: 40px; border-radius: 8px; }
          #voice.hz.hz-music:not(.waiting) .np-c-meta b { font: 500 14px/1.35 var(--sans); letter-spacing: 0; -webkit-line-clamp: 1; padding: 0; }
          #voice.hz.hz-music:not(.waiting) .np-c-meta span { font-size: 13px; margin: 0; }
          #voice.hz.hz-music:not(.waiting) .np-card button { width: 44px; height: 44px; }
          #voice.hz.hz-music:not(.waiting) .np-card button svg { width: 17px; height: 17px; }
          #voice.hz.hz-music.hz-show:not(.waiting) #standClock { opacity: 0; pointer-events: none; }

          /* her words */
          #voice.hz .hz-now { font: 400 26px/1 var(--serif); color: var(--text-muted); position: absolute; transition: opacity .25s; }
          #voice.hz:not(.waiting):not(.hz-day):not(.cooking) .hz-now { display: block; }
          #voice.hz.hz-show .hz-now { opacity: 0; }
          #voice.hz #voiceCaption, #voice.hz #voiceHeard { left: 50%; transform: translateX(-50%); width: min(660px, calc(100vw - 56px)); max-width: none;
            top: var(--hz-words); height: calc(var(--hz-say) * 3.78); margin: 0; padding: 0; text-align: center; align-content: safe center; text-wrap: pretty;
            font: 400 var(--hz-say)/1.26 var(--serif); letter-spacing: -.01em; color: var(--text); }
          #voice.hz #voiceHeard { display: -webkit-box; -webkit-line-clamp: 3; color: var(--text-muted); font-size: calc(var(--hz-say) * .8); height: auto; min-height: 0; }
          #voice.hz #voiceCaption:not(:empty) ~ #voiceHeard, #voice.hz.waiting #voiceCaption, #voice.hz.waiting #voiceHeard, #voice.hz.hz-day #voiceHeard { display: none; }
          #voice.hz #voiceCaption .w { opacity: .5; }
          #voice.hz #voiceCaption .w.on { opacity: 1; }
          #voice.hz[data-state="error"] #voiceCaption { font: 400 18px/1.45 var(--sans); letter-spacing: 0; color: var(--text-muted); }
          #voice.hz #voiceState { left: 0; right: 0; top: calc(var(--hz-top) - 94px); font: 400 16px/24px var(--sans); text-align: center; transition: opacity .25s; pointer-events: none; }
          #voice.hz.waiting #voiceState { top: calc(var(--hz-top) - 40px); opacity: 0; }
          #voice.hz[data-state="speaking"] #voiceState, #voice.hz.hz-day #voiceState, #voice.hz.cooking #voiceState { opacity: 0; }
          #voice.hz.waiting.hz-show:not(.hz-music):not(.has-brief) #voiceState { opacity: 1; }
          #voice.hz.hz-said #voiceState { opacity: 1 !important; }
          #voice.hz.has-thought.waiting #voiceState::after { content: ""; }

          /* the alarm */
          #voice.hz.hz-day #standClock { height: auto; top: var(--hz-ring); }
          #voice.hz.hz-day #voiceCaption { top: calc(var(--hz-ring) + var(--hz-clock) * .95 + 8px); height: 52px; font: 400 18px/26px var(--sans); letter-spacing: 0; }
          #voice.hz .alarm-ring { width: auto; left: 0; right: 0; display: flex; justify-content: center; }
          #voice.hz .alarm-ring[hidden] { display: none !important; }
          #voice.hz .alarm-ring button { flex: none; width: 200px; height: 60px; border-radius: 30px; font-size: 17px; }
          #voice.hz .alarm-ring #arSnooze { flex: none; background: #16150F; color: #F3F0E8; }
          #voice.hz .alarm-ring #arStop { background: none; color: #16150F; box-shadow: inset 0 0 0 2px #16150F; }

          /* cooking: the step has the sky, the planet sinks */
          #voice.hz .cook { left: 50%; transform: translateX(-50%); width: min(640px, calc(100vw - 56px)); top: 0; bottom: calc(100% - var(--hz-top)); height: auto; align-self: stretch; align-content: safe center; }
          @media (orientation: landscape) and (max-height: 520px) { #voice.hz .cook:not(.prep):not(.long) { padding-top: max(30px, env(safe-area-inset-top)); }
            #voice.hz .cook:not(.prep):not(.long):has(.ck-note) { padding-top: max(52px, env(safe-area-inset-top)); }
            #voice.hz .cook.long:has(.ck-note) .ck-text { font-size: 20px; } }  /* End stays clear of the buttons a touch brings up */
          #voice.hz .cook .ck-text { font: 400 clamp(24px, 3.4vw, 32px)/1.24 var(--serif); }
          #voice.hz .cook .ck-chips span, #voice.hz .cook .ck-chips button, #voice.hz .cook .ck-foot button { height: 44px; border-radius: 22px; padding: 0 18px; font-size: 15px; }
          #voice.hz.cooking .hz-moons, #voice.hz.cooking .hz-now { display: none; }

          /* the buttons: a few seconds after a touch */
          #voice.hz .top, #voice.hz .controls { position: absolute; z-index: 4; transition: opacity .3s var(--ease); }
          #voice.hz:not(.hz-show) .top, #voice.hz:not(.hz-show) .controls { opacity: 0; pointer-events: none; }
          #voice.hz .top { left: 0; right: 0; width: auto; max-width: none; top: max(10px, env(safe-area-inset-top)); padding: 0 max(20px, env(safe-area-inset-right)) 0 max(20px, env(safe-area-inset-left)); }
          #voice.hz .top .brand, #voice.hz .np-mini { display: none; }
          #voice.hz .top .readouts { margin-left: auto; }
          #voice.hz .ghost { width: 44px; height: 44px; }
          #voice.hz .controls { left: 0; right: 0; bottom: max(20px, calc(env(safe-area-inset-bottom) + 4px)); display: flex; flex-direction: row; justify-content: center; gap: 22px; pointer-events: none; }
          #voice.hz .controls button { pointer-events: auto; }
          #voice.hz:not(.hz-show) .controls button { pointer-events: none; }
          #voice.hz .round, #voice.hz .round.end { width: 54px; height: 54px; background: #12110E; color: #F0ECE3; }
          #voice.hz .talk { width: 64px; height: 64px; }
          #voice.hz.hz-day .top, #voice.hz.hz-day .controls { display: none; }
          #voice.hz .cam-pip { bottom: calc(100% - var(--hz-top) + 12px); }

          @media (orientation: landscape) {
            #voice.hz { --hz-clock: min(20vw, 43vh); --hz-say: clamp(24px, min(4.5vw, 9.7vh), 60px); --hz-song: clamp(24px, min(4.6vw, 10vh), 52px); --hz-words: 21vh; --hz-ring: 6vh; }
            #voice.hz .hz-now { left: max(72px, calc(env(safe-area-inset-left) + 13px)); top: 36px; }
            #voice.hz.hz-music:not(.waiting) #standClock { left: auto; right: max(72px, calc(env(safe-area-inset-right) + 13px)); top: 24px; }
            #voice.hz.has-brief.waiting #standClock { flex-direction: row; gap: 48px; }
            #voice.hz.waiting.hz-show #standClock .d, #voice.hz.waiting.hz-said #standClock .d { opacity: 0; }
            #voice.hz.has-brief { --hz-clock: min(14vw, 32vh); }
            #voice.hz.has-brief .hz-moons { display: none; }
            #voice.hz.hz-music { --hz-clock: min(9vw, 19.4vh); }
            #voice.hz.hz-music.waiting #standClock { display: block; top: 17vh; height: auto; left: max(74px, calc(env(safe-area-inset-left) + 15px)); right: max(74px, calc(env(safe-area-inset-right) + 15px)); }
            #voice.hz.hz-music.waiting #standClock .t { position: absolute; right: 0; top: -4px; }
            #voice.hz.hz-music.waiting #standClock .np-card { width: calc(100% - 25vw); grid-template-columns: min(38vh, 24vw) 52px 52px 52px 1fr; grid-template-rows: 1fr auto; column-gap: 12px; row-gap: 14px; }
            #voice.hz.hz-music.waiting .np-c-art { grid-row: 1 / 3; margin-right: 0; }
            #voice.hz.hz-music.waiting .np-c-meta { grid-column: 2 / 6; grid-row: 1; align-content: center; padding-left: 12px; }
            #voice.hz.hz-music.waiting .np-card button { grid-row: 2; position: relative; left: 12px; }
            #voice.hz.hz-music.waiting .hz-moons { position: absolute; right: max(74px, calc(env(safe-area-inset-right) + 15px)); top: calc(17vh + min(9vw, 19.4vh) + 12px); display: grid; justify-items: end; }
            #voice.hz.hz-music.waiting .alarm-chip, #voice.hz.hz-music.waiting .timers { position: absolute; right: 0; top: calc(var(--hz-clock) + 6px); flex-wrap: wrap; justify-content: flex-end; }
            #voice.hz.hz-music.waiting .timers { top: calc(var(--hz-clock) + 50px); }
            #voice.hz.hz-music.waiting:has(.hz-moon + .hz-moon) .timers { top: calc(var(--hz-clock) + 82px); }
            #voice.hz.hz-day { --hz-clock: min(17vw, 36vh); }
            #voice.hz .alarm-ring { top: calc(var(--hz-top) - 70px); gap: min(220px, 26vw); }
            #voice.hz #voiceHeard { top: calc(var(--hz-words) + var(--hz-say) * .8); }
          }
          @media (orientation: portrait) {
            #voice.hz { --hz-clock: min(35vw, 26vh); --hz-say: clamp(26px, 8.4vw, 56px); --hz-song: clamp(26px, 8vw, 44px); --hz-words: 34vh; --hz-ring: 20vh; }
            #voice.hz .hz-now { left: 0; right: 0; top: max(64px, calc(env(safe-area-inset-top) + 14px)); text-align: center; }
            #voice.hz.hz-music:not(.waiting) #standClock { left: calc(50% - 115px); right: auto; top: calc(max(64px, env(safe-area-inset-top) + 14px) + 44px); }
            #voice.hz.has-brief { --hz-clock: min(25vw, 16vh); }
            #voice.hz.hz-music { --hz-clock: min(22vw, 12vh); }
            #voice.hz.hz-music.waiting #standClock { top: max(9vh, calc(env(safe-area-inset-top) + 12px)); height: auto; justify-content: flex-start; }
            #voice.hz.hz-music.waiting #standClock .np-card { order: 3; margin-top: 86px; width: min(74vw, 38vh); grid-template-columns: 1fr 52px 52px 52px 1fr; column-gap: 14px; row-gap: 14px; justify-items: center; }
            #voice.hz.hz-music.waiting .np-c-art, #voice.hz.hz-music.waiting .np-c-meta { grid-column: 1 / 6; }
            #voice.hz.hz-music.waiting .np-c-meta { justify-items: center; text-align: center; width: 100%; }
            #voice.hz.hz-music.waiting .np-c-prev { grid-column: 2; } #voice.hz.hz-music.waiting .np-c-play { grid-column: 3; } #voice.hz.hz-music.waiting .np-c-next { grid-column: 4; }
            #voice.hz.hz-music.waiting .hz-moons { position: absolute; left: 0; right: 0; top: calc(max(9vh, env(safe-area-inset-top) + 12px) + min(22vw, 12vh) + 10px); display: flex; justify-content: center; gap: 22px; }
            #voice.hz.hz-music.waiting.hz-asking #standClock .np-card { margin-top: 12px; width: min(74vw, 38vh - 20px); }
            #voice.hz.hz-music.waiting .timers { margin-top: 46px; }
            #voice.hz .alarm-ring { top: auto; bottom: calc(100% - var(--hz-top) + 40px); gap: 12px; flex-wrap: wrap; }
            #voice.hz .alarm-ring button { width: min(42vw, 200px); }
            #voice.hz .cook { padding-top: env(safe-area-inset-top); }
          }
          #voice.hz.hz-music.waiting .hz-moon { position: static; transform: none; min-width: 0; min-height: 32px; padding: 4px 0; display: flex; gap: 8px; align-items: center; }
          #voice.hz.hz-music.waiting .hz-moon b { max-width: 104px; }
          #voice.hz.hz-music.waiting.hz-asking:not(:has(.tm-btns)) .hz-moons { display: none; }`;  // a finished timer keeps its name: its buttons go under it
        document.head.append(css);

        const root = $("voice"), clock = $("standClock").querySelector(".t");
        const sky = tmNode("canvas", "hz-sky"), moonsBox = tmNode("div", "hz-moons"), nowBox = tmNode("div", "hz-now");
        sky.setAttribute("aria-hidden", "true"); nowBox.setAttribute("aria-hidden", "true");
        root.prepend(sky);
        root.querySelector(".stage").append(moonsBox, nowBox);
        const has = (c) => root.classList.contains(c), night = () => "night" in document.documentElement.dataset;

        // ---- where everything is: one planet, and an orbit that runs parallel to its edge ----
        const G = { w: 0, h: 0, r: 0, top: 0, sky: 0, cx: 0, wide: true };
        const measure = () => {
          const w = root.clientWidth, h = root.clientHeight;
          if (!w || !h) return;
          G.w = w; G.h = h; G.cx = w / 2; G.wide = w > h;
          G.r = w * (G.wide ? 1.174 : 1.3);
          G.top = has("cooking") ? h - 56 : h - (G.wide ? Math.max(72, h * .257) : h * .17);
          G.sky = has("cooking") ? G.top - 26 : G.wide ? h * .076 : h * .2;  // cooking: her moon stays low, clear of the step
          const dpr = Math.min(2, devicePixelRatio || 1);
          sky.width = Math.round(w * dpr); sky.height = Math.round(h * dpr);
          root.style.setProperty("--hz-top", `${G.top.toFixed(1)}px`);
          root.style.setProperty("--hz-sky", `${G.sky.toFixed(1)}px`);
          S.drawn = "";
          placeMoons();
        };
        const edge = (x, r) => G.top + G.r - Math.sqrt(Math.max(0, r * r - (x - G.cx) ** 2));
        const orbitR = () => G.r + G.top - G.sky;
        const S = { drawn: "", up: 0, top: 0, lvl: 0, ph: 0, line: 1, x: 0, y: 0, size: 10, last: 0, orbit: 1, second: 0, secondAt: null, swing: 0, rest: 0 };

        // ---- her moons: what's next, the most pressing first ----
        const time = (d) => new Date(d).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }).replace(/[^0-9:.]/g, "");
        const Next = { at: 0, title: "", start: 0 };
        const loadNext = async () => {
          Next.at = Date.now();
          if (ME?.role !== "admin") return;
          try {
            const n = (await (await api("/api/widget")).json()).next || {};
            Next.title = n.title || ""; Next.start = n.start ? Date.parse(n.start) : 0;
          } catch {}
          drawMoons();
        };
        let marks = [];
        window.__standDraws = () => S.count;
        const listMoons = () => {
          const all = [], now = (Date.now() + Tm.skew) / 1000;
          const timers = Tm.list.filter((t) => !t.done || now - t.done < TIMER_SHOW_S);
          for (const t of [...timers].sort((a, b) => !!b.done - !!a.done || a.ends - b.ends))
            all.push({ kind: "timer", name: t.label || "Timer", text: t.done ? "Done" : fmtLeft(t.ends - now), color: t.done ? "#F07A2B" : "" });
          if (V.thought) all.push({ kind: "thought", name: "She has", text: "a thought", color: "#F5B43C" });
          const left = Alm.at - Date.now();
          if (Alm.at && left > 0 && left < 12 * 3600e3) all.push({ kind: "alarm", name: "Alarm", text: time(Alm.at) });
          if (Next.title && Next.start > Date.now() && Next.start - Date.now() < 12 * 3600e3) all.push({ kind: "event", name: Next.title, text: time(Next.start) });
          return all.slice(0, 2);
        };
        const spot = (i) => {
          const dx = marks.length < 2 && !G.wide ? 0 : G.w * (G.wide ? .3474 : .27) * (i ? -1 : 1);
          return { x: G.cx + dx, y: edge(G.cx + dx, orbitR()) };
        };
        const placeMoons = () => {
          [...moonsBox.children].forEach((el, i) => {
            const p = has("hz-music") ? null : spot(i);
            el.style.left = p ? `${p.x}px` : ""; el.style.top = p ? `${p.y - 10}px` : "";
          });
        };
        const drawMoons = () => {
          if (!has("hz")) return;
          const was = marks.map((m) => m.kind + m.name).join();
          marks = listMoons();
          if (marks.map((m) => m.kind + m.name).join() !== was || moonsBox.children.length !== marks.length) {  // same ones: only their times change
            moonsBox.replaceChildren(...marks.map((m) => {
              const b = tmNode("button", "hz-moon"); b.type = "button";
              b.append(tmNode("b", "", m.name), tmNode("span"));
              b.onclick = (e) => {
                e.stopPropagation();
                if (m.kind === "alarm") { Alm.menu = !Alm.menu; drawAlarm(); }
                else if (m.kind === "thought") $("vfig").click();
                else $("standClock").click();
              };
              return b;
            }));
            placeMoons();
          }
          marks.forEach((m, i) => { const s = moonsBox.children[i].lastChild; if (s.textContent !== m.text) s.textContent = m.text; });
          if (has("waiting")) root.classList.toggle("hz-asking", !!root.querySelector("#standClock .alarm-chip:not([hidden]) button, #standClock .tm-btns"));
        };

        // ---- music: while it plays, and for two minutes after a pause so Play is at hand ----
        let heardAt = 0;
        const song = () => {
          const st = NP.st;
          if (st?.playing) heardAt = Date.now();
          return !!(st && st.connected && st.title && (st.playing || Date.now() - heardAt < 120e3));
        };
        const progress = () => {
          const st = NP.st;
          return st?.duration ? Math.min(1, ((st.progress || 0) + (st.playing ? (performance.now() - NP.at) / 1000 : 0)) / st.duration) : 0;
        };
        const mode = () => {
          const ringing = !!Alm.ringing, music = !ringing && !has("has-brief") && song();
          if (has("hz-day") !== ringing) root.classList.toggle("hz-day", ringing);
          if (has("hz-music") !== music) { root.classList.toggle("hz-music", music); placeMoons(); }
        };

        // ---- the drawing ----
        const paint = (t) => {
          if (!G.w) measure();
          if (!G.w) return;
          const c = sky.getContext("2d"), dt = Math.min(.05, t - (S.last || t)), still = calm.matches; S.last = t;
          const ease = (v, to, tau) => { const n = v + (to - v) * (still ? 1 : 1 - Math.exp(-dt / tau)); return Math.abs(to - n) < (Math.abs(to) > 2 ? .1 : .004) ? to : n; };
          const st = vFig.dataset.state, day = has("hz-day"), rest = has("waiting") && !day, music = rest && has("hz-music");
          const dark = night() && !day, grey = V.muted || st === "error";
          const loud = S.bands ? (S.bands[0] + S.bands[1] + S.bands[2] + S.bands[3] + S.bands[4]) / 5 : 0;
          const want = rest ? 0 : Math.min(1, loud * (st === "speaking" ? 2.2 : st === "listening" ? 1.5 : 0) + (st === "thinking" ? .14 : 0));
          S.lvl = ease(S.lvl, want, want > S.lvl ? .09 : .32);
          S.up = ease(S.up, 1, .28);
          S.rest = ease(S.rest, has("hz-rest") ? 1 : 0, has("hz-rest") ? .4 : .12);
          S.top = S.top ? ease(S.top, G.top, .3) : G.top;
          S.orbit = ease(S.orbit, rest && !music && !has("hz-show") && !dark ? 1 : 0, .25);
          if (S.lvl > 0) S.ph += dt * (3.2 + 3 * S.lvl);
          S.swing = ease(S.swing, st === "thinking" && !rest ? 1 : 0, .4);
          if (S.swing > 0) S.sw = (S.sw || 0) + dt * 2; else S.sw = 0;

          // where the moon belongs
          let to;
          if (day) to = { x: G.cx, y: G.top, size: 13 };
          else if (music) { const half = G.r * Math.sin(Math.min(1.2, Math.acos(Math.max(-1, 1 - (G.h - G.top) / G.r)))), x = Math.round(2 * (G.cx + Math.min(half, G.cx) * (2 * progress() - 1))) / 2; to = { x, y: edge(x, G.r), size: 9 }; }
          else if (rest) to = { ...(marks.length || G.wide ? spot(0) : { x: G.cx, y: edge(G.cx, orbitR()) }), size: has("cooking") && has("hz-show") ? 0 : dark ? 8 : 10 };  // the mic is where her low moon sits
          else { const x = G.cx + Math.sin(S.sw) * 84 * S.swing; to = { x, y: edge(x, G.r) - (has("cooking") ? 22 : 46) - (still ? 0 : (has("cooking") ? 4 : 10) * S.lvl), size: 10 }; }
          if (!S.x || (music && Math.abs(to.x - S.x) + Math.abs(to.y - S.y) < 2)) Object.assign(S, { x: to.x, y: to.y });  // along with the song: a few steps a second
          if (!S.last0) { S.last0 = 1; S.size = to.size; }
          S.x = ease(S.x, to.x, rest ? .3 : .22); S.y = ease(S.y, to.y, rest ? .3 : .22); S.size = ease(S.size, to.size, .2);
          const named = !(G.wide && has("has-brief")) && !has("cooking"), two = rest && !music && named && marks.length > 1;
          if (two) S.secondAt = spot(1);
          S.second = ease(S.second, two ? 1 : 0, .25);

          const colors = marks.map((m) => m.color).join();
          const now = [S.lvl, S.up, S.top, S.orbit, S.x, S.y, S.size, S.second, S.rest, S.lvl > 0 ? S.ph : 0].map((v) => v.toFixed(2)).join() +
            [day, dark, grey, music, named, colors, sky.width].join();
          if (now === S.drawn) return;  // nothing moved: leave the screen as it is
          S.drawn = now; S.count = (S.count || 0) + 1;

          const k = sky.width / G.w, ink = day ? "#FBF9F4" : dark ? "#D0503F" : "#F0ECE3";
          const cy = S.top + G.r + (1 - S.up) * (G.h - G.top + 20);
          c.setTransform(k, 0, 0, k, 0, 0); c.clearRect(0, 0, G.w, G.h);
          if (S.orbit > 0) {
            c.globalAlpha = S.orbit * (1 - .4 * S.rest); c.strokeStyle = "#45423A"; c.lineWidth = 1.5;
            c.beginPath(); c.arc(G.cx, cy, orbitR(), Math.PI, 2 * Math.PI); c.stroke(); c.globalAlpha = 1;
          }
          // The planet's edge and its bands: waves run outward from the middle with her voice, smaller further in.
          const amp = still ? 0 : (G.wide ? 15 : 13) * S.lvl, lift = still ? 5 * S.lvl : 0, spread = G.w * .36;
          const curve = (inset, share, lag) => {
            const r = G.r - inset + lift;
            for (let x = -8; x <= G.w + 8; x += 4) {
              const d = x - G.cx, y = cy - Math.sqrt(Math.max(0, r * r - d * d));
              const wave = amp ? amp * share * Math.exp(-((d / spread) ** 2)) * Math.cos(Math.sqrt(d * d + 900) / 27 - S.ph + lag) : 0;
              x === -8 ? c.moveTo(x, y - wave) : c.lineTo(x, y - wave);
            }
          };
          const red = grey ? "#8C877C" : "#E8453A", band = grey ? "#6F6A60" : "#B8301F";
          if (dark) {
            c.beginPath(); curve(0, 1, 0); c.strokeStyle = grey ? "#4A463F" : "#7E2A20"; c.lineWidth = 2; c.stroke();
          } else {
            if (S.rest > 0) {  // resting: only its edge, as in a dark room; the filled planet is most of the light
              c.globalAlpha = S.rest; c.beginPath(); curve(0, 1, 0); c.strokeStyle = grey ? "#4A463F" : "#8E3226"; c.lineWidth = 2; c.stroke();
            }
            c.globalAlpha = S.rest > .99 ? 0 : 1 - S.rest;  // all the way off: a black pixel uses no power
            c.beginPath(); curve(0, 1, 0); c.lineTo(G.w + 8, G.h + 8); c.lineTo(-8, G.h + 8); c.closePath(); c.fillStyle = red; c.fill();
            c.strokeStyle = band;
            const u = G.r / 1000;
            for (const [inset, width, share, lag] of [[36, 15, .8, .7], [78, 22, .55, 1.4], [128, 15, .35, 2], [172, 20, .25, 2.6]]) {
              if (inset * u - 20 > G.h - S.top) continue;
              c.beginPath(); curve(inset * u, share, lag); c.lineWidth = width * u; c.stroke();
            }
            c.globalAlpha = 1;
          }
          if (music) {  // the part of the song that's played
            c.beginPath();
            for (let x = -4; x < S.x; x += 4) x === -4 ? c.moveTo(x, edge(x, G.r)) : c.lineTo(x, edge(x, G.r));
            c.lineTo(S.x, edge(S.x, G.r)); c.globalAlpha = 1 - .4 * S.rest; c.strokeStyle = ink; c.lineWidth = dark ? 2 : 5 - 3 * S.rest; c.lineCap = "round"; c.stroke(); c.globalAlpha = 1;
          }
          const dot = (x, y, size, color, a) => { c.globalAlpha = a * (1 - .3 * S.rest); c.fillStyle = color; c.beginPath(); c.arc(x, y, size, 0, 2 * Math.PI); c.fill(); c.globalAlpha = 1; };
          if (S.second > 0 && S.secondAt) dot(S.secondAt.x, S.secondAt.y, dark ? 8 : 10, (two && marks[1]?.color) || ink, S.second);
          dot(S.x, S.y - (day && amp ? amp * Math.cos(30 / 27 - S.ph) : 0), S.size, (rest && !music && named && marks[0]?.color) || ink, 1);
        };
        const orbDraw = drawOrb;
        drawOrb = function (bands, t) { if (!has("hz")) return orbDraw(bands, t); S.bands = bands; paint(t); };

        // ---- resting: a quiet minute, and the stand goes dark and still ----
        const REST_MS = 60e3;
        let restTimer = 0, pause = 0, seen = "";
        const quiet = () => {
          const alarm = Alm.at ? Alm.at - Date.now() : 0;  // the sunrise before it is to be seen
          return has("waiting") && V.open && !Alm.ringing && !(alarm > 0 && alarm < SUNRISE_MIN * 60e3) && !Cam.on && vFig.dataset.state !== "error"
            && !["cooking", "hz-show", "hz-asking", "hz-said"].some(has) && !marks.some((m) => m.text === "Done") && !document.querySelector("dialog[open]");
        };
        /** What the drawing shows; the clock and the times are words, which need none. */
        const shown = () => [has("hz-music"), night(), V.muted, marks.map((m) => m.kind + m.name + m.color), NP.st?.title, NP.st?.playing,
          has("hz-music") && Math.floor(Date.now() / 20e3)].join();
        const wake = () => {
          clearTimeout(pause);
          if (!has("hz-rest")) return;
          root.classList.remove("hz-rest");
          if (V.open && !V.raf) animateOrb();
          post({ cmd: "page-note", text: "stand awake" });
        };
        /** Draws until what changed has settled, then stops asking for frames: the screen itself slows down then. */
        const settle = () => {
          clearTimeout(pause);
          if (V.open && !V.raf) animateOrb();
          let count = -1;
          const stop = () => {
            if (!has("hz-rest")) return;
            if (S.count !== count) { count = S.count; pause = setTimeout(stop, 500); return; }  // still fading
            cancelAnimationFrame(V.raf); V.raf = 0;
          };
          pause = setTimeout(stop, 1500);
        };
        const rest = () => {
          if (!has("hz") || !V.open) return;
          if (!quiet()) { restTimer = setTimeout(rest, 5000); return; }
          root.classList.add("hz-rest"); seen = shown(); settle();
          post({ cmd: "page-note", text: "stand rests" });
        };
        const stir = () => { clearTimeout(restTimer); wake(); if (has("hz") && V.open) restTimer = setTimeout(rest, REST_MS); };
        const whileResting = () => {  // something was updated: worth waking for, worth drawing, or only words
          if (!has("hz-rest")) return;
          if (!quiet()) return stir();
          if (shown() !== seen) { seen = shown(); settle(); }
        };

        // ---- the buttons ----
        let hide = 0;
        const reveal = (ms = 5000) => {
          if (!has("hz")) return;
          stir();
          root.classList.add("hz-show"); clearTimeout(hide);
          hide = setTimeout(() => { if (V.muted || vFig.dataset.state === "error" || !$("voiceMission").hidden) reveal(); else root.classList.remove("hz-show"); }, ms);
        };
        // Not for the cook card's own buttons: these would come up over its End, under his second tap.
        root.addEventListener("pointerdown", (e) => e.target.closest?.(".cook button") ? stir() : reveal(), true);
        root.addEventListener("focusin", (e) => { if (e.target.matches?.(":focus-visible")) reveal(); });
        let said = 0;
        const tell = () => {  // "Snoozed for 9 minutes", "Alarm off", what went wrong: shown a moment where it's otherwise hidden
          if (!has("waiting") || !vState.textContent || vState.textContent === STATE_TEXT.wake) return root.classList.remove("hz-said");
          root.classList.add("hz-said"); clearTimeout(said);
          said = setTimeout(() => { root.classList.remove("hz-said"); if (V.state === "wake") vState.textContent = STATE_TEXT.wake; }, 5000);
        };
        new MutationObserver(tell).observe(vState, { childList: true, characterData: true, subtree: true });

        // ---- following the page ----
        const refresh = () => { if (!has("hz")) return; mode(); drawMoons(); whileResting(); };
        const wrap = (f) => function (...a) { const r = f.apply(this, a); try { refresh(); } catch (err) { console.warn("stand", err); } return r; };
        drawAlarm = wrap(drawAlarm); drawTimers = wrap(drawTimers); drawNowPlaying = wrap(drawNowPlaying); drawBrief = wrap(drawBrief);
        const setClock = () => {
          const at = time(Date.now());
          if (nowBox.textContent !== at) nowBox.textContent = at;
          if (clock.textContent !== at) clock.textContent = at;
        };
        // A screen that's on all night wears where it's always lit: everything moves a few pixels each minute, too slow to see.
        const drift = () => {
          const m = Date.now() / 60e3;
          root.style.setProperty("--hz-dx", `${(G.w * .008 * Math.sin(m * .7)).toFixed(1)}px`);
          root.style.setProperty("--hz-dy", `${(G.h * .008 * Math.cos(m * .43)).toFixed(1)}px`);
        };
        let minute = 0;
        const onMinute = () => {  // on the minute; the page's own timer is up to 15 s late
          clearTimeout(minute);
          if (!has("hz") || !V.open) return;
          setClock(); drift(); if (has("waiting")) tickClock();
          if (Date.now() - Next.at > 10 * 60e3) loadNext();
          refresh();
          minute = setTimeout(onMinute, 60000 - Date.now() % 60000 + 30);
        };
        let was = "";
        const follow = () => {
          const is = [has("open"), has("hz"), has("waiting"), has("cooking"), has("has-thought"), has("has-brief"), vFig.dataset.state].join();
          if (is === was) return;
          const before = was.split(","), opened = has("open") && has("hz") && (before[0] !== "true" || before[1] !== "true");
          was = is;
          stir();
          if (!has("hz")) return;
          if (opened) { S.up = calm.matches ? 1 : 0; S.x = 0; S.top = 0; measure(); reveal(); onMinute(); }
          else if (String(has("cooking")) !== before[3]) measure();
          if (vFig.dataset.state === "error") reveal();
          tell(); refresh();
        };
        new MutationObserver(follow).observe(root, { attributes: true, attributeFilter: ["class", "data-state"] });
        new ResizeObserver(() => { if (has("hz")) { S.x = 0; measure(); if (has("hz-rest")) settle(); } }).observe(root);
        const show = showStand;
        showStand = function () { show(); root.classList.toggle("hz", V.stand); if (!V.stand) { root.classList.remove("hz-rest", "hz-show", "hz-said", "hz-music", "hz-day", "hz-asking"); requestAnimationFrame(sizeOrb); } };
        showStand();
        document.addEventListener("visibilitychange", () => { if (!document.hidden) { S.drawn = ""; stir(); onMinute(); } });
        post({ cmd: "page-note", text: "stand ready" });
      } catch (err) { post({ cmd: "page-note", text: "stand failed: " + err.message }); }
    })();
    """
}
