#!/usr/bin/env python3
"""zhl.py <workdir> [--interval 300] [--once] : live commentary (highlights) from the near-live transcript.

Every interval: take transcript lines newer than the cursor (+2 min of context), ask Claude (claude -p, non-interactive,
no tools) for 0-3 highlights in the {t, tag, label, comment} schema, validate, append to <workdir>/highlights.jsonl.
highlights.jsonl is append-only and is its own source of truth (the model's judgement; not derivable from video).
Cursor: state/zhl_cursor (fallback: last t in highlights.jsonl / transcript start).
Health: if the recorder looks stalled (no new segment for > 60 s and not ENDED), append one warning item per incident.
Heartbeat: state/zhl.json
env: AL_CLAUDE (default: claude), AL_CLAUDE_MODEL (optional --model), AL_EVENT_NAME, AL_HL_LANG (language of the notes, default English)
"""
import json, os, re, subprocess, sys, time, datetime
from pathlib import Path

args = sys.argv[1:]
WORK = Path(args[0]).expanduser().resolve()
INTERVAL = int(args[args.index("--interval") + 1]) if "--interval" in args else 300
ONCE = "--once" in args
TR, ST, TS, HL = WORK / "transcript", WORK / "state", WORK / "ts", WORK / "highlights.jsonl"
ST.mkdir(parents=True, exist_ok=True)
CLAUDE = os.environ.get("AL_CLAUDE", "claude")
TAGS = {"must", "fun", "skip", "intro", "next"}
EVENT = os.environ.get("AL_EVENT_NAME", "online event")
OUT_LANG = os.environ.get("AL_HL_LANG", "English")
NAME = re.compile(r"^s(\d{6})_t(\d{10})_d(\d{5})\.m4s$")

def log(*a): print(datetime.datetime.now().strftime("[%H:%M:%S]"), *a, flush=True)
def atomic_json(p, obj):
    tmp = p.with_name("." + p.name + ".tmp"); tmp.write_text(json.dumps(obj, ensure_ascii=False)); os.replace(tmp, p)
def read_json(p, d=None):
    try: return json.loads(Path(p).read_text())
    except Exception: return d

def transcript():
    out = []
    for f in sorted(TR.glob("w*.json")) if TR.exists() else []:
        out += read_json(f, {}).get("segments", [])
    return sorted(out, key=lambda x: x["t"])

def highlights():
    hs = []
    if HL.exists():
        for l in HL.read_text(encoding="utf-8").splitlines():
            try: hs.append(json.loads(l))
            except Exception: pass
    return hs

def append(items):
    with open(HL, "a", encoding="utf-8") as f:
        for it in items: f.write(json.dumps(it, ensure_ascii=False) + "\n")
        f.flush(); os.fsync(f.fileno())

def wall(t):
    s = read_json(TS / "session.json")
    return datetime.datetime.fromtimestamp(s["t0_wall_epoch"] + t).strftime("%H:%M:%S") if s else f"t={t:.0f}"

def last_segment_age():
    newest = 0
    for rd in TS.glob("run*"):
        for f in os.listdir(rd):
            if NAME.match(f): newest = max(newest, os.path.getmtime(rd / f))
    return time.time() - newest if newest else None

PROMPT = """You are a viewing companion. The user is watching an online event ("{event}") with time-shift
(they may pause, rewind, or step away). Write short "highlight" notes so that when they come back they know which
parts are worth watching.

Below is the recent near-live transcript (automatic speech recognition, may contain errors). Each line starts with
[seconds] = media time. "Context" was already covered; pick highlights ONLY from "New part".

Highlights already written (do not repeat):
{existing}

--- Context ---
{context}
--- New part ---
{new}
--- End ---

Output ONLY a JSON array (no prose before or after), 0-3 items. Return [] if nothing stands out.
Each item: {{"t": one of the [seconds] values of the New part (the line where the topic starts),
 "tag": one of "must|fun|skip|intro|next",
 "label": "headline, at most 30 characters",
 "comment": "one-line remark, at most 80 characters: why it is worth watching"}}
Tags: must = do not miss, fun = fun/interesting, skip = safe to skip (long chatter, reading out steps),
intro = start of a talk (who talks about what), next = cliffhanger / want to see what comes next.
Write label and comment in {lang}.
"""

def ask_claude(ctx_lines, new_lines, existing):
    fmt = lambda ls: "\n".join(f"[{l['t']:.1f}] {l['text']}" for l in ls) or "(none)"
    ex = "\n".join(f"- {wall(h['t'])} {h.get('label','')}" for h in existing[-15:]) or "(none yet)"
    prompt = PROMPT.format(event=EVENT, lang=OUT_LANG, existing=ex, context=fmt(ctx_lines), new=fmt(new_lines))
    cmd = [CLAUDE, "-p", "--output-format", "json", "--disallowedTools", "Bash,Edit,Write,Read,WebFetch,WebSearch,Task,Glob,Grep,NotebookEdit"]
    if os.environ.get("AL_CLAUDE_MODEL"): cmd += ["--model", os.environ["AL_CLAUDE_MODEL"]]
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDECODE") and k != "CLAUDE_CODE_ENTRYPOINT"}
    r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=180, env=env, cwd=str(ST))
    if r.returncode != 0: raise RuntimeError(f"claude rc={r.returncode} {r.stderr[:300]}")
    text = json.loads(r.stdout).get("result", "")
    m = re.search(r"\[.*\]", text, re.S)
    return json.loads(m.group(0)) if m else []

def main():
    log(f"zhl start work={WORK} interval={INTERVAL}s")
    warned = False
    while True:
        t_start = time.time(); status = "idle"; added = 0; err = None
        try:
            ended = (TS / "ENDED").exists()
            age = last_segment_age()
            if not ended and age is not None and age > 60:
                if not warned:
                    append([{"id": f"warn-{int(time.time())}", "t": 0, "tag": "next", "label": f"⚠ recording stalled for {int(age // 60)} min",
                             "comment": f"as of {datetime.datetime.now():%H:%M}: no new segment. Check the capture Mac.",
                             "written_at": time.time(), "kind": "warning"}])
                    warned = True; log(f"warning appended (segment age {age:.0f}s)")
            else: warned = False
            lines = transcript()
            hs = highlights()
            cur = read_json(ST / "zhl_cursor")
            cursor = cur["t"] if cur else max([h["t"] for h in hs if h.get("kind") != "warning"], default=-1)
            new = [l for l in lines if l["t"] > cursor]
            if new:
                ctx = [l for l in lines if cursor - 120 <= l["t"] <= cursor]
                items = ask_claude(ctx, new, [h for h in hs if h.get("kind") != "warning"])
                valid_t = {round(l["t"], 1): l["t"] for l in new}
                out = []
                for it in items[:3]:
                    t = valid_t.get(round(float(it.get("t", -1)), 1))
                    if t is None:  # snap to the nearest new line start
                        t = min((l["t"] for l in new), key=lambda x: abs(x - float(it.get("t", -1e9))), default=None)
                        if t is None or abs(t - float(it.get("t", -1e9))) > 5: continue
                    tag = it.get("tag") if it.get("tag") in TAGS else "fun"
                    out.append({"id": f"h-{int(t)}", "t": t, "tag": tag, "label": str(it.get("label", ""))[:40],
                                "comment": str(it.get("comment", ""))[:120], "written_at": time.time()})
                if out: append(out)
                added = len(out)
                atomic_json(ST / "zhl_cursor", {"t": new[-1]["t"], "at": time.time()})
                status = "processed"
                log(f"new lines {len(new)} [{new[0]['t']:.0f}..{new[-1]['t']:.0f}] -> {added} highlights ({time.time()-t_start:.0f}s)")
            if ended and not new and (read_json(ST / "ztrans.json", {}) or {}).get("status") == "done":
                atomic_json(ST / "zhl.json", {"at": time.time(), "status": "done", "added": 0}); log("done; exit"); return
        except Exception as e:
            err = str(e)[:300]; status = "error"; log("ERROR", err)
        atomic_json(ST / "zhl.json", {"at": time.time(), "status": status, "added": added, "error": err})
        if ONCE: return
        time.sleep(max(5, INTERVAL - (time.time() - t_start)))

if __name__ == "__main__":
    main()
