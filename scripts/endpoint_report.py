"""What ending his turn on a pitch fall would have done, from brain/endpoint_pauses.jsonl (voice_ws._log_pause).
For each fall threshold: statements it would end sooner (ms saved) and pauses where he went on after more than
VOICE_PITCH_END_MS of silence, i.e. would have been cut off. Usage: python scripts/endpoint_report.py [log]"""
import json
import os
import sys

path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.getenv("THURSDAY_BRAIN_DIR", "brain"), "endpoint_pauses.jsonl")
END_MS = int(os.getenv("VOICE_PITCH_END_MS", "400"))
rows = [json.loads(line) for line in open(path, encoding="utf-8") if line.strip()]
st = [r for r in rows if r["kind"] == "statement" and r["fall"] is not None]
print(f"{len(rows)} pauses, {len(st)} statements with a pitch reading "
      f"({sum(r['outcome'] == 'ended' for r in st)} ended the turn, {sum(r['outcome'] == 'continued' for r in st)} he went on)")
for thr in (1.5, 2, 2.5, 3, 4, 5):
    hit = [r for r in st if r["fall"] >= thr]
    saved = [r["applied_ms"] - max(END_MS, r["decided_ms"]) for r in hit if r["outcome"] == "ended" and r["mode"] != "on"]
    cut = [r for r in hit if r["outcome"] == "continued" and r["silence_ms"] >= END_MS]
    print(f"  fall >= {thr:>3} st: {len(hit):3} pauses | ends sooner {len(saved):3}x, "
          f"~{(sum(saved) // len(saved)) if saved else 0} ms each | would cut him off {len(cut)}x")
level = [r for r in st if r["fall"] <= 0.5]
print(f"  level or rising end: {len(level)} pauses, he went on {sum(r['outcome'] == 'continued' for r in level)}x")
