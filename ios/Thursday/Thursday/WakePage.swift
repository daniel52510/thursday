/// "Listen for Hey THURSDAY" in Settings, Voice (2026-12-25), added by the app: only the app can listen by itself, so the
/// page has nothing for it in a browser. NativeVoice keeps the choice and says how it's going (__thursdayWake).
enum WakePage {
    static let script = """
    (() => {
      const post = (m) => window.webkit.messageHandlers.thursday.postMessage(m);
      try {
        let now = { on: false, state: "off" }, draw = null;
        const SAYS = {
          off: "Off.",
          starting: "Getting ready.",
          waiting: "Listening. Nothing leaves this iPhone until you say it.",
          paused: "Paused while something else has the microphone.",
          failed: "It couldn't get the microphone. Turn it off and on to try again.",
          denied: "THURSDAY needs the microphone: iPhone Settings, THURSDAY, Microphone.",
        };
        window.__thursdayWake = (m) => { now = m; draw?.(); };
        const voice = PANES.voice;
        PANES.voice = async function (body) {
          const sw = el("button", { className: "switch", type: "button", role: "switch" }), said = note();
          sw.setAttribute("aria-label", "Listen for Hey THURSDAY");
          draw = () => { sw.setAttribute("aria-checked", String(now.on)); say(said, SAYS[now.state] || "", now.state === "failed" || now.state === "denied"); };
          sw.onclick = () => { now = { on: !now.on, state: now.on ? "off" : "starting" }; draw(); post({ cmd: "wake-listen", on: now.on }); };
          draw();
          body.append(el("h3", { className: "set-h", textContent: "Hey THURSDAY" }),
            el("p", { className: "set-p", textContent: "This iPhone listens by itself, on the lock screen too, until you turn it off or close the app. It shows the orange dot and uses some battery." }),
            el("div", { className: "set-toggle" }, el("span", { textContent: "Listen for Hey THURSDAY" }), sw), said);
          post({ cmd: "wake-state" });
          return voice.call(this, body);
        };

        // Orbit covers the page while they talk after "Hey THURSDAY" (Orbit.swift): it steps aside when the page has
        // something to show, and wears the page's colours.
        const root = $("voice"), aside = () => {
          const why = !V.open ? "" : ["cooking", "stand", "has-brief"].find((c) => root.classList.contains(c))
            || (root.dataset.state === "error" && "an error") || (!$("alarmRing").hidden && "an alarm") || (!$("camPip").hidden && "the camera")
            || (!$("voiceMission").hidden && "a mission") || (document.querySelector("dialog[open]") && "a window");
          if (why) post({ cmd: "orbit-aside", why });
        };
        const eye = new MutationObserver(aside);
        eye.observe(root, { attributes: true, attributeFilter: ["class", "data-state"] });  // one call: vFig is root
        for (const id of ["alarmRing", "camPip", "voiceMission"]) eye.observe($(id), { attributes: true, attributeFilter: ["hidden"] });
        document.querySelectorAll("dialog").forEach((d) => eye.observe(d, { attributes: true, attributeFilter: ["open"] }));
        const look = () => {
          const css = getComputedStyle(document.documentElement), hex = (n) => css.getPropertyValue(n).trim();
          post({ cmd: "orbit-look", ground: hex("--bg"), ink: hex("--text"), night: "night" in document.documentElement.dataset });
        };
        new MutationObserver(look).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme", "data-night"] });
        matchMedia("(prefers-color-scheme: dark)").addEventListener("change", look);
        look();
        post({ cmd: "page-note", text: "wake ready" });
      } catch (err) { post({ cmd: "page-note", text: "wake failed: " + err.message }); }
    })();
    """
}
