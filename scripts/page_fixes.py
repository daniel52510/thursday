#!/usr/bin/env python3
"""Copies the iPhone app's page fixes into static/index.html, for browsers (Safari on the phone and the Mac).

The app adds these scripts to the page itself (ios/Thursday/Thursday/*Page.swift, PageFixes.swift), so they work whatever
version of the page the Mac serves. That stays the one original: change it there, run this, and commit both. In the app
the copy in the page does nothing, or everything would run twice.

    scripts/page_fixes.py            write the copy
    scripts/page_fixes.py --check    only say whether it's current (exit 1 if not)
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "ios/Thursday/Thursday"
PAGE = ROOT / "static/index.html"
SCRIPTS = ["PageFixes", "ChatPage", "MusicPage", "TouchPage", "VoicePage", "StandPage"]  # the app's order (WebShell.swift)
BEGIN, END = "<!-- page fixes: begin -->", "<!-- page fixes: end -->"
TO_APP = "window.webkit.messageHandlers.thursday.postMessage"

# What's different in a browser. Each must be found exactly once, so a change in the app can't pass by unnoticed.
IN_BROWSER = {
    # "This iPhone" is the page's own <audio> there, with the page's own volume.
    "MusicPage": [('const here = () => NP.st?.output === "phone";', "const here = () => false;"),
                  ("const inApp = true;", "const inApp = false;")],
    # Android's own vibration stays; it isn't a haptic to pass on.
    "TouchPage": [('try { navigator.vibrate = () => { feel("medium"); return true; }; } catch {}', "")],
}

# What the app would do with a message. No haptics in a browser; Share is the browser's, where it has one (https).
SHIM = """const thpToApp = (m) => {
    if (m.cmd === "share") navigator.share?.({ text: m.text }).catch(() => {});  // closed without sharing: fine
    else if (m.cmd === "page-note" && !m.text.endsWith("ready")) console.warn("page fixes:", m.text);
  };
  if (!navigator.share) document.head.insertAdjacentHTML("beforeend", "<style>.thp-share { display: none; }</style>");"""


def script(name: str) -> str:
    """One script as the app gives it to the page: the Swift string, its indentation and escapes undone."""
    found = re.search(r'static let script = """\n(.*?)\n( *)"""', (APP / f"{name}.swift").read_text(), re.S)
    if not found:
        raise SystemExit(f"{name}.swift: no script found")
    text = "\n".join(line.removeprefix(found[2]) for line in found[1].split("\n"))
    if re.search(r"(?<!\\)(?:\\\\)*\\[^\\]", text):
        raise SystemExit(f"{name}.swift: an escape other than \\\\, which this doesn't read")
    text = text.replace("\\\\", "\\")
    for old, new in IN_BROWSER.get(name, []):
        if text.count(old) != 1:
            raise SystemExit(f"{name}.swift: expected once, found {text.count(old)} times: {old}")
        text = text.replace(old, new)
    text = text.replace(TO_APP, "thpToApp")
    if "messageHandlers" in text or "</script" in text:
        raise SystemExit(f"{name}.swift: something here wouldn't work inside the page")
    return text


def block() -> str:
    body = "\n".join(f"  // {name}.swift\n{script(name)}" for name in SCRIPTS)
    return (f"{BEGIN}\n<!-- Written by scripts/page_fixes.py from the iPhone app's scripts: change them there, not here. -->\n"
            f"<script>\nif (!window.webkit?.messageHandlers?.thursday) {{  // the app adds its own\n  {SHIM}\n{body}\n}}\n</script>\n{END}\n")


def page_with_fixes(page: str) -> str:
    new = block()
    if BEGIN in page:
        head, rest = page.split(BEGIN, 1)
        return head + new + rest.split(END + "\n", 1)[1]
    head, tail = page.rsplit("</body>", 1)
    return head + new + "</body>" + tail


if __name__ == "__main__":
    now = PAGE.read_text()
    want = page_with_fixes(now)
    if now == want:
        print("static/index.html has the current page fixes")
    elif "--check" in sys.argv[1:]:
        raise SystemExit("static/index.html is behind the app's page fixes: run scripts/page_fixes.py")
    else:
        PAGE.write_text(want)
        print(f"wrote {len(block()) // 1024} KB of page fixes into static/index.html")
