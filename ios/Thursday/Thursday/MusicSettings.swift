import Foundation

/// Settings, Music (2026-12-26), added by the app: how much data "This iPhone" music uses. A browser can't tell which
/// network it's on, so the page has nothing for it there. PhoneMusic keeps the choice and says how it's going
/// (__thursdayData).
enum MusicSettings {
    static let script = """
    (() => {
      const post = (m) => window.webkit.messageHandlers.thursday.postMessage(m);
      try {
        let now = { saver: false, saving: false, link: "" }, draw = null;
        const row = () => now.saver ? "Data saver" : "";
        window.__thursdayData = (m) => {
          now = m; draw?.();
          const said = document.querySelector('#setTabs [data-page="music"] small');
          if (said) said.textContent = row();
        };
        SET_PAGES.music = { title: () => "Music", now: row, admin: true };
        SET_LIST[0].splice(SET_LIST[0].indexOf("voice") + 1, 0, "music");
        PANES.music = async function (body) {
          const sw = el("button", { className: "switch", type: "button", role: "switch" }), said = el("p", { className: "set-p" });
          sw.setAttribute("aria-label", "Data saver. Less data on Wi-Fi too");
          said.setAttribute("role", "status");
          draw = () => {
            sw.setAttribute("aria-checked", String(now.saver));
            const on = now.link === "cellular" ? "On cellular now" : now.link === "Wi-Fi" ? "On Wi-Fi now" : "Now";
            said.textContent = `Cellular always uses less. ${on}: about ${now.saving ? 43 : 72} MB an hour.`;
          };
          sw.onclick = () => { now = { ...now, saver: !now.saver }; draw(); post({ cmd: "music-saver", on: now.saver }); };
          draw();
          body.append(setGroup(el("div", { className: "set-toggle" },
            el("span", {}, "Data saver", el("small", { textContent: "Less data on Wi-Fi too, for music on this iPhone" })), sw)), said);
          post({ cmd: "music-data" });
        };
        post({ cmd: "music-data" });
        post({ cmd: "page-note", text: "music settings ready" });
      } catch (err) { post({ cmd: "page-note", text: "music settings failed: " + err.message }); }
    })();
    """
}
