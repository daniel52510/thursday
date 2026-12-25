/// The chat's feel (2026-12-24), added from the app:
/// - Messages ease in, and her words come at a steady pace instead of in the network's bursts (at most ~0.1 s behind).
/// - A button back to the newest message when he has scrolled up.
/// - A message that got no answer says so, with Try again. That asks the server first what it has: a finished answer is
///   shown, not asked for twice (she may have sent an email in it); a message that never arrived is simply sent.
/// - What he was typing is kept per chat, also when the app closes; a message that never arrived too.
/// - Share under each reply (ShareSheet).
/// Runs after PageFixes, whose openConversation marks a chat being filled in (__thpQuiet: nothing eases in then).
enum ChatPage {
    static let script = """
    (() => {
      const post = (m) => window.webkit.messageHandlers.thursday.postMessage(m);
      try {
        const css = document.createElement("style");
        css.textContent = `
          .msg.user.thp-new { animation: thp-rise .24s cubic-bezier(.2,.8,.2,1); }
          .msg.assistant.thp-new { animation: thp-appear .24s ease-out; }
          @keyframes thp-rise { from { opacity: 0; transform: translateY(10px); } }
          @keyframes thp-appear { from { opacity: 0; } }
          .msg.assistant .actions { transition: opacity .2s var(--ease); }
          .msg.assistant:has(.md.cursor) .actions, .msg.assistant:has(.thinking-shimmer) .actions { opacity: 0; pointer-events: none; }
          .md.cursor pre:not(:has(.code-head)) { padding-top: 45px; }  /* room for its header, so finishing doesn't jump */
          main > header { position: relative; z-index: 2; }
          main > header::after, .composer-wrap::before { content: ""; position: absolute; left: 0; right: 0; height: 18px; pointer-events: none; }
          main > header::after { top: 100%; background: linear-gradient(var(--bg), transparent); }
          .composer-wrap { position: relative; }
          .composer-wrap::before { bottom: 100%; background: linear-gradient(transparent, var(--bg)); }
          .thp-jump { position: absolute; left: 50%; bottom: calc(100% + 12px); width: 44px; height: 44px; margin-left: -22px; z-index: 3; border-radius: 999px;
            display: grid; place-items: center; background: var(--surface); color: var(--text); border: 1px solid var(--rule-strong);
            box-shadow: 0 6px 20px -8px rgba(0,0,0,.45); opacity: 0; transform: translateY(8px) scale(.92); visibility: hidden;
            transition: opacity .18s var(--ease), transform .18s var(--ease), visibility 0s .18s; }
          .thp-jump.on { opacity: 1; transform: none; visibility: visible; transition-delay: 0s; }
          body.is-empty .thp-jump { display: none; }
          .thp-err { display: grid; justify-items: start; gap: 4px; padding: 12px 16px 14px; border-radius: 16px; background: var(--soft); max-width: 360px; animation: thp-appear .2s ease-out; }
          .thp-err b { font: 600 15px/1.4 var(--sans); color: var(--text); }
          .thp-err span { font: 400 14px/1.45 var(--sans); color: var(--text-muted); overflow-wrap: anywhere; }
          .thp-err button { margin-top: 8px; min-height: 44px; padding: 0 20px; border-radius: 999px; font: 500 15px var(--sans); background: var(--inverse-bg); color: var(--inverse-text); }
          .thp-err button:disabled { opacity: .55; }
          .msg.thp-noanswer .actions, .msg.thp-lost .regen { display: none; }
          .thp-stopped { font: 400 14px var(--sans); color: var(--text-muted); }`;
        document.head.append(css);

        const ease = (el) => { if (!window.__thpQuiet) { el.classList.add("thp-new"); el.addEventListener("animationend", () => el.classList.remove("thp-new"), { once: true }); } };
        let starting = null;  // the send() whose messages are being made right now
        let live = null;      // the send() waiting for its answer

        // ---- messages ----
        const addU = addUser, addA = addAssistant;
        addUser = function (text, viaVoice, atts) {
          addU(text, viaVoice, atts);
          const m = thread.lastElementChild;
          m.thpText = text; ease(m);
          if (starting) starting.user = m;
        };

        // The reply as he'd paste it: no markdown marks, list numbers kept, no code header.
        const plain = (md) => {
          const c = md.cloneNode(true);
          c.querySelectorAll(".code-head").forEach((n) => n.remove());
          c.querySelectorAll("li").forEach((li) => {
            const list = li.parentElement, n = [...list.children].indexOf(li);
            const mark = document.createTextNode(list.tagName === "OL" ? `${(list.start || 1) + n}. ` : "• ");
            (li.firstElementChild?.tagName === "P" ? li.firstElementChild : li).prepend(mark);
          });
          c.style.cssText = "position:fixed;left:-9999px;top:0;width:600px";
          document.body.append(c);
          const text = c.innerText.trim();
          c.remove();
          return text;
        };

        addAssistant = function () {
          const v = addA(), m = v.el, md = m.querySelector(".md"), s = starting;
          ease(m);
          if (s) s.view = v;
          const share = document.createElement("button");
          share.className = "icon-btn thp-share"; share.title = "Share"; share.setAttribute("aria-label", "Share");
          share.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 15V3.5M8 7l4-3.8L16 7M7 10.5H6A1.5 1.5 0 0 0 4.5 12v7A1.5 1.5 0 0 0 6 20.5h12a1.5 1.5 0 0 0 1.5-1.5v-7a1.5 1.5 0 0 0-1.5-1.5h-1"/></svg>`;
          share.onclick = () => post({ cmd: "share", text: plain(md) });
          m.querySelector(".regen").before(share);

          // A steady pace: each step shows a part of what's waiting, up to the end of a word.
          const { append, set, finish, error } = v;
          let waiting = "", timer = 0, begun = false;
          const step = () => {
            timer = 0;
            if (!waiting) return;
            let n = Math.max(3, Math.ceil(waiting.length * 0.3));
            const space = waiting.slice(n, n + 14).search(/\\s/);
            if (space >= 0) n += space + 1;
            if (/[\\uD800-\\uDBFF]/.test(waiting[n - 1] || "")) n += 1;  // never half an emoji
            append(waiting.slice(0, n)); waiting = waiting.slice(n);
            if (waiting) timer = setTimeout(step, 33);
          };
          const drop = () => { clearTimeout(timer); timer = 0; const rest = waiting; waiting = ""; return rest; };
          v.append = (delta) => {
            if (!begun) { begun = true; append(delta); return; }  // her first word: at once
            waiting += delta;
            if (!timer) timer = setTimeout(step, 33);
          };
          v.set = (full) => { drop(); begun = true; set(full); };
          v.finish = (meta) => { const rest = drop(); if (rest) append(rest); finish(meta); };
          v.error = (msg) => {
            if (!s) return error(msg);
            s.failed = true;
            const [, why] = /^Couldn't get a reply: (.*)$/s.exec(msg) || [], answered = why == null || /^server returned/.test(why);
            if (!s.got) s.user?.classList.add("thp-failed");
            m.classList.add("thp-lost"); m.classList.toggle("thp-noanswer", !begun);
            const box = document.createElement("div");
            box.className = "thp-err"; box.setAttribute("role", "alert");
            box.innerHTML = `<b></b><span></span><button type="button">Try again</button>`;
            const [title, text, again] = box.children;
            title.textContent = answered ? "THURSDAY couldn’t answer" : begun ? "The connection dropped" : "No answer from your Mac";
            text.textContent = answered ? (why || msg) : begun ? "The rest of this reply didn’t arrive." : "Your message is still here.";
            again.onclick = async () => {
              again.disabled = true; again.textContent = "Trying";
              try { await retry(s, !answered); }
              catch { text.textContent = "Still can’t reach your Mac. Your message is still here."; }
              again.disabled = false; again.textContent = "Try again";
            };
            m.querySelector(".col").insertBefore(box, m.querySelector(".actions"));
            saveDraft(); scrollDown();
          };
          return v;
        };

        // ---- sending, and trying again ----
        const sendIt = send;
        send = async function (text, atts) {
          const s = starting = { got: false, failed: false, stopped: false, view: null, user: null };
          let done;
          try { done = sendIt(text, atts); } finally { starting = null; }
          live = s;
          saveDraft();
          await done;
          if (live === s) live = null;
          const m = s.view?.el;
          if (s.stopped && !s.failed && m?.isConnected && !m.querySelector(".md").textContent.trim()) {
            m.classList.add("thp-noanswer");
            m.querySelector(".md").innerHTML = `<span class="thp-stopped">Stopped</span>`;
          }
          drawJump();
        };
        document.addEventListener("click", (e) => { if (controller && live && e.target.closest?.("#sendBtn")) live.stopped = true; }, true);

        // Where the server has this message among his (it may not have it at all), and whether it's been answered.
        // By its words, nearest its place on screen: a message that never arrived shifts the count.
        const onServer = async (m) => {
          if (!conversationId) return { at: -1, answered: false };
          const res = await api(`/api/conversations/${encodeURIComponent(conversationId)}/messages?limit=2000`, { signal: AbortSignal.timeout(12000) });
          if (res.status === 404) return { at: -1, answered: false };
          if (!res.ok) throw new Error(`server returned ${res.status}`);
          const rows = await res.json(), his = rows.map((r, i) => [r, i]).filter(([r]) => r.role === "user"), place = userIndex(m);
          let at = -1;
          his.forEach(([r], i) => { if (r.content.trim() === (m.thpText || "").trim() && (at < 0 || Math.abs(i - place) <= Math.abs(at - place))) at = i; });
          if (at < 0 && !m.classList.contains("thp-failed") && place < his.length) at = place;
          return { at, answered: at >= 0 && rows[his[at][1] + 1]?.role === "assistant" };
        };
        const rewind = async (m, { at }) => {
          if (at >= 0) {
            const res = await api(`/api/conversations/${encodeURIComponent(conversationId)}/truncate`, { method: "POST",
              headers: { "Content-Type": "application/json" }, body: JSON.stringify({ from_user_turn: at }), signal: AbortSignal.timeout(12000) });
            if (!res.ok) throw new Error(`server returned ${res.status}`);
            while (m.nextSibling) m.nextSibling.remove();
          } else {  // the server never had it: only it and its failed reply go, what came after stays
            while (m.nextSibling && !m.nextSibling.matches?.(".msg.user")) m.nextSibling.remove();
          }
          m.remove();
        };
        let rewinding = false;
        rewindTo = async function (m) {  // edit and regenerate
          if (controller || rewinding) return false;
          rewinding = true;
          try { await rewind(m, await onServer(m)); return true; }
          catch { alert("Couldn’t reach your Mac, so nothing was changed."); return false; }
          finally { rewinding = false; }
        };
        const retry = async (s, dropped) => {
          const m = s.user;
          if (controller || rewinding || !m?.isConnected) return;
          rewinding = true;
          try {
            const id = conversationId, there = await onServer(m);
            if (conversationId !== id || !m.isConnected) return;  // he went elsewhere meanwhile
            if (dropped && there.answered) { m.classList.remove("thp-failed"); openConversation(id); return; }
            await rewind(m, there);
          } finally { rewinding = false; }
          send(m.thpText, m.atts);
        };

        // ---- what he was typing ----
        const KEY = (id) => `thpDraft:${id || "new"}`;
        let keeping = true, naming = false, soon = 0;
        const saveDraft = () => {
          clearTimeout(soon);
          if (!keeping) return;
          const lost = [...thread.querySelectorAll(".msg.user.thp-failed")].pop();
          store.set(KEY(conversationId), (input.value.trim() ? input.value : lost?.thpText) || null);
        };
        const loadDraft = () => { input.value = store.get(KEY(conversationId)) || ""; autosize(); };
        input.addEventListener("input", () => { clearTimeout(soon); soon = setTimeout(saveDraft, 250); });
        addEventListener("pagehide", saveDraft);
        document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") saveDraft(); });
        const setConv = setConversation, touchConv = touchConversation, del = deleteConversation;
        setConversation = function (id) {
          if (naming) { store.set(KEY(conversationId), null); setConv(id); saveDraft(); return; }  // the new chat got its id: the same chat
          saveDraft(); setConv(id); loadDraft();
        };
        touchConversation = function (id, title) {
          if (live) live.got = true;
          naming = true;
          try { touchConv(id, title); } finally { naming = false; }
        };
        deleteConversation = async function (c) {
          await del(c);
          if (!conversations.some((x) => x.id === c.id)) store.set(KEY(c.id), null);
        };
        document.addEventListener("click", (e) => {  // signing out: nothing of his stays for the next person
          if (e.target.closest?.("#settingsDialog button")?.textContent.trim() !== "Sign out") return;
          keeping = false;
          try { Object.keys(localStorage).filter((k) => k.startsWith("thpDraft:")).forEach((k) => localStorage.removeItem(k)); } catch {}
        }, true);
        if (!input.value) loadDraft();

        // ---- back to the newest ----
        const jump = document.createElement("button");
        jump.type = "button"; jump.className = "thp-jump"; jump.setAttribute("aria-label", "Jump to the latest message");
        jump.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5v14M6 13l6 6 6-6"/></svg>`;
        document.querySelector(".composer-wrap").append(jump);
        const drawJump = () => jump.classList.toggle("on", scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight > 240);
        scroller.addEventListener("scroll", drawJump, { passive: true });
        new ResizeObserver(drawJump).observe(thread);
        jump.onclick = () => {
          pinned = true;
          const end = scroller.scrollHeight - scroller.clientHeight, far = scroller.clientHeight * 2;
          if (controller || calm.matches) { scroller.scrollTop = end; return; }  // still writing: follow at once
          if (end - scroller.scrollTop > far) scroller.scrollTop = end - far;    // a long way: the last stretch glides
          scroller.scrollTo({ top: end, behavior: "smooth" });
        };

        post({ cmd: "page-note", text: "chat ready" });
      } catch (err) { post({ cmd: "page-note", text: "chat failed: " + err.message }); }
    })();
    """
}
