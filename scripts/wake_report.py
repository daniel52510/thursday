#!/usr/bin/env python3
"""How "Hey THURSDAY" on the iPhone is doing, from the app's own log (WakeLog): battery per hour while it listens, how
often it woke, near misses, and how long until the Mac listened. The log holds numbers and states, never sound or words.

    scripts/wake_report.py                  fetch the log from the iPhone (cable or the same Wi-Fi) and report
    scripts/wake_report.py --since 21:30    only from then on today, or "2026-12-26 21:30"
    scripts/wake_report.py voice.log        a log fetched earlier

Wake rate: note the time, say it 20 times (wait until each conversation closes), then --since that time: wakes / 20.
False wakes: leave it by the TV or music without calling her, then --since: every wake is a false one.
Battery: an hour or more off the charger, better a night. Charging time doesn't count.
"""
import argparse
import json
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

APP = "io.github.daniel52510.thursday"
TICK = re.compile(r"wake: (start|on|stop).*?battery (-?\d+)% (\w+), heard (\d+) s, ([\d.]+) ms a step, slowest (\d+), near (\d+), "
                  r"best ([\d.]+), peak (-?\d+) dBFS")


def fetch() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        found = Path(tmp, "devices.json")
        subprocess.run(["xcrun", "devicectl", "list", "devices", "--json-output", found], check=True, capture_output=True)
        phones = [d["identifier"] for d in json.loads(found.read_text())["result"]["devices"]
                  if d.get("hardwareProperties", {}).get("deviceType") == "iPhone"]
        if not phones:
            raise SystemExit("No iPhone found: connect it with a cable, or the same Wi-Fi, and unlock it.")
        got = subprocess.run(["xcrun", "devicectl", "device", "copy", "from", "--device", phones[0], "--domain-type", "appDataContainer",
                              "--domain-identifier", APP, "--source", "Library/Application Support/voice.log",
                              "--destination", f"{tmp}/voice.log"], capture_output=True, text=True)
        if got.returncode:
            raise SystemExit("Couldn't fetch the log: " + (got.stderr or got.stdout).strip().splitlines()[-1])
        return Path(tmp, "voice.log").read_text()


def report(text: str, since: datetime | None) -> str:
    heard = off_s = steps_ms = 0.0
    drop = near = 0
    slowest, best, last = 0, 0.0, None
    wakes, waits, silent = [], [], 0
    for line in text.splitlines():
        stamp, _, what = line.partition(" ")
        try:
            at = datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)  # the log is in UTC
        except ValueError:
            continue
        if since and at < since:
            continue
        if m := TICK.search(what):
            level, power, secs = int(m[2]), m[3], int(m[4])
            if m[1] != "start":
                heard += secs
                steps_ms += float(m[5]) * secs
                near += int(m[7])
                slowest, best = max(slowest, int(m[6])), max(best, float(m[8]))
                if last and last[2] == power == "unplugged":  # both ends off the charger
                    off_s += (at - last[0]).total_seconds()
                    drop += last[1] - level
            last = None if m[1] == "stop" else (at, level, power)
        elif m := re.search(r"wake: heard, score ([\d.]+), app (.+?), voice", what):
            wakes.append(f"  {at:%b %d %H:%M:%S}  {m[1]}  app {m[2]}")
        elif m := re.search(r"she listens after (\d+) ms", what):
            waits.append(int(m[1]))
        elif "the Mac didn't answer" in what:
            silent += 1
    if not heard and not wakes:
        return "Nothing in the log for that time: is Listen for Hey THURSDAY on? It writes every 10 minutes."
    hours = heard / 3600
    out = [f"Listened {hours:.1f} h, {steps_ms / heard if heard else 0:.1f} ms of work for every 80 ms of sound (slowest {slowest} ms)"]
    out.append(f"Battery {drop / (off_s / 3600):.1f}% an hour ({drop}% in {off_s / 3600:.1f} h off the charger)" if off_s >= 1800
               else "Battery: needs at least half an hour off the charger")
    out.append(f"Woke {len(wakes)} times" + (f", {len(wakes) / hours:.1f} an hour" if hours >= 0.5 else "") +
               f"; near misses {near}" + (f"; the Mac didn't answer {silent}" if silent else ""))
    if waits:
        waits.sort()
        out.append(f"Until the Mac listened: {waits[len(waits) // 2]} ms in the middle, {waits[-1]} ms at worst")
    return "\n".join(out + wakes[-40:])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("log", nargs="?")
    ap.add_argument("--since")
    args = ap.parse_args()
    since = None
    if args.since:
        since = datetime.fromisoformat(args.since if "-" in args.since else f"{datetime.now():%Y-%m-%d} {args.since}")
    print(report(Path(args.log).read_text() if args.log else fetch(), since))


if __name__ == "__main__":
    main()
