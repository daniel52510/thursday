/// Fixes to the page itself, made from the app (2026-12-24) until they're in static/index.html:
/// - Closing voice mode threw in the app: the native clock had no suspend(), so what came after it never ran (letting
///   the screen lock again).
/// - Regenerate sent the question without its photos and documents.
/// - A chat opened as an empty screen, and stayed one when the Mac didn't answer. Now it shows it's loading, and says
///   when it couldn't, with a way to try again. The same at launch, where the home greeting showed first.
enum PageFixes {
    static let script = """
    (() => {
      const note = (text) => window.webkit.messageHandlers.thursday.postMessage({ cmd: "page-note", text });
      try {
        nativeClock.suspend ||= () => Promise.resolve();

        regenerate = async function (a) {
          let u = a.previousElementSibling;
          while (u && !u.classList.contains("user")) u = u.previousElementSibling;
          if (!u) return;
          const t = u.querySelector(".body")?.textContent, atts = u.atts;
          if ((t || atts) && await rewindTo(u)) send(t, atts);
        };

        const css = document.createElement("style");
        css.textContent = `
          .thp-load { display: grid; gap: 34px; padding: 4px 0; animation: thp-in .2s ease-out; }
          .thp-load .thinking-shimmer:nth-child(even) { width: 60%; justify-self: end; align-items: flex-end; }
          .thp-fail { margin: 22vh auto 0; max-width: 300px; display: grid; justify-items: center; gap: 8px; text-align: center; animation: thp-in .2s ease-out; }
          .thp-fail b { font: 600 18px/1.35 var(--sans); color: var(--text); }
          .thp-fail span { font: 400 15px/1.5 var(--sans); color: var(--text-muted); }
          .thp-fail button { margin-top: 10px; min-height: 44px; padding: 0 22px; border-radius: 999px; font: 500 15px var(--sans);
            background: var(--inverse-bg); color: var(--inverse-text); }
          @keyframes thp-in { from { opacity: 0; } }`;
        document.head.append(css);

        const TIMEOUT = window.__thpTimeout || 12000;
        let turn = 0;
        const clearNotes = () => thread.querySelectorAll(".thp-load, .thp-fail").forEach((n) => n.remove());
        const loading = () => {
          clearNotes();
          const box = document.createElement("div");
          box.className = "thp-load"; box.setAttribute("role", "status"); box.setAttribute("aria-label", "Loading the chat");
          box.innerHTML = `<div class="thinking-shimmer"><i></i><i></i><i></i></div>`.repeat(3);
          thread.prepend(box);
        };
        const failed = (id) => {
          clearNotes();
          const box = document.createElement("div");
          box.className = "thp-fail"; box.setAttribute("role", "alert");
          box.innerHTML = `<b>Couldn’t load this chat</b><span>Your Mac didn’t answer. Nothing is lost.</span><button type="button">Try again</button>`;
          box.lastChild.onclick = () => openConversation(id);
          thread.prepend(box);
        };

        openConversation = async function (id) {
          const mine = ++turn, still = () => mine === turn && conversationId === id;
          closeAgentic();
          if (controller) controller.abort();
          setConversation(id);
          thread.innerHTML = "";
          setEmpty(false);
          closeNav();
          const wait = setTimeout(() => { if (still()) loading(); }, 150);  // a quick answer needs no placeholder
          try {
            const res = await api(`/api/conversations/${encodeURIComponent(id)}/messages`, { signal: AbortSignal.timeout(TIMEOUT) });
            if (!still()) return;
            if (res.status === 404) { conversations = conversations.filter((x) => x.id !== id); newChat(); return; }
            if (!res.ok) throw new Error(`server returned ${res.status}`);
            const rows = await res.json();
            if (!still()) return;
            const sent = [...thread.querySelectorAll(":scope > .msg")];  // said while it was loading: stays last
            thread.innerHTML = "";
            window.__thpQuiet = true;  // the whole chat fades in as one (ChatPage eases in new messages)
            try {
              for (const r of rows) {
                if (r.role === "user") addUser(r.content, false, r.attachments);
                else { const v = addAssistant(); v.set(r.content); v.finish(); }
              }
            } finally { window.__thpQuiet = false; }
            if (!calm.matches) thread.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 180, easing: "ease-out" });
            thread.append(...sent);
            setEmpty(!rows.length && !sent.length);
            scrollDown(true);
          } catch { if (still()) failed(id); }
          finally { clearTimeout(wait); }
        };

        // A list that couldn't be asked for isn't an empty one.
        loadConversations = async function () {
          try {
            const res = await api("/api/conversations");
            if (!res.ok) throw new Error();
            conversations = await res.json();
          } catch {
            if (!conversations.length) { convList.innerHTML = `<div class="conv-empty">Couldn’t load your conversations</div>`; return; }
          }
          renderConversations();
        };

        // At launch the page asks a few things before it opens the last chat: show that chat loading, not the greeting.
        if (conversationId && !location.hash && !thread.children.length) {
          const id = conversationId, mine = turn;
          setEmpty(false); loading();
          setTimeout(() => { if (turn === mine && conversationId === id && thread.querySelector(".thp-load")) failed(id); }, TIMEOUT);
        }
        note("page fixes ready");
      } catch (err) { note("page fixes failed: " + err.message); }
    })();
    """
}
