#!/usr/bin/env python3
"""zpost.py <workdir> [--align <other-recording>] [--offset-guess SECONDS] [--title "..."]

After the event: export a session into <workdir>/export/.

Without --align:
  export/recording.mp4   all segments joined (stream copy, no re-encode)
  export/highlights.json live commentary (warnings excluded), times in recording.mp4 time
  export/transcript.srt  near-live transcript

With --align <other-recording> (e.g. a separate full-quality screen recording of the same event that has the same
audio): the offset D (t_other = t_almostlive + D) is found by audio cross-correlation, and highlights.json /
transcript.srt are shifted into the other recording's time. Items outside the other recording are dropped.
The guess for D comes from --offset-guess, else from the other file's mtime minus its duration (its start).

Nothing outside <workdir>/export is written. The other recording is only read.
env: AL_FFMPEG (default: ffmpeg on PATH)
"""
import json, os, re, subprocess, sys
from pathlib import Path
import numpy as np

FF = os.environ.get("AL_FFMPEG", "ffmpeg")
args = sys.argv[1:]
if not args or args[0].startswith("-"):
    print(__doc__); sys.exit(2)
def opt(name, default=None):
    return args[args.index(name) + 1] if name in args else default
W = Path(args[0]).expanduser().resolve()
OUT = W / "export"; OUT.mkdir(exist_ok=True)
OTHER = Path(opt("--align")).expanduser().resolve() if opt("--align") else None
TITLE = opt("--title", W.name)
NAME = re.compile(r"^s(\d{6})_t(\d{10})_d(\d{5})\.m4s$")
def log(*a): print("[zpost]", *a, flush=True)

def concat_ts():
    out = OUT / "recording.mp4"
    runs = sorted(p for p in (W / "ts").iterdir() if p.is_dir() and p.name.startswith("run"))
    parts = []
    for r in runs:
        segs = sorted(f for f in os.listdir(r) if NAME.match(f))
        if not segs: continue
        raw = OUT / f".{r.name}.fmp4"
        with open(raw, "wb") as o:
            o.write((r / "init.mp4").read_bytes())
            for f in segs: o.write((r / f).read_bytes())
        part = OUT / f".{r.name}.mp4"
        subprocess.run([FF, "-v", "error", "-y", "-i", str(raw), "-c", "copy", "-movflags", "+faststart", str(part)], check=True)
        raw.unlink(); parts.append(part)
    if not parts: sys.exit("no segments")
    if len(parts) == 1: os.replace(parts[0], out)
    else:
        lst = OUT / ".concat.txt"; lst.write_text("".join(f"file '{p}'\n" for p in parts))
        subprocess.run([FF, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", "-movflags", "+faststart", str(out)], check=True)
        for p in parts: p.unlink()
        lst.unlink()
    log("recording.mp4", out.stat().st_size // 1_000_000, "MB")
    return out

def pcm(path, start, dur, sr=4000):
    r = subprocess.run([FF, "-v", "error", "-ss", str(start), "-t", str(dur), "-i", str(path), "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"], capture_output=True)
    return np.frombuffer(r.stdout, dtype=np.float32)

def xcorr_offset(other, ts_mp4, guess, t_ts=None, search=30.0):
    """returns D (t_other = t_ts + D) or None. Compares 120 s of our audio at t_ts (default: 600 s after
    the LATER of the two starts, so both recordings cover it) with the other recording's audio."""
    sr = 4000; win = 120.0
    if t_ts is None: t_ts = 600.0 + max(0.0, -guess)
    a = pcm(ts_mp4, t_ts, win, sr)
    b = pcm(other, max(0, t_ts + guess - search), win + 2 * search, sr)
    if len(a) < sr * 30 or len(b) < len(a): return None
    a = (a - a.mean()) / (a.std() + 1e-9); b = (b - b.mean()) / (b.std() + 1e-9)
    n = 1 << int(np.ceil(np.log2(len(a) + len(b))))
    c = np.fft.irfft(np.fft.rfft(b, n) * np.conj(np.fft.rfft(a, n)), n)[: len(b) - len(a) + 1]
    k = int(np.argmax(c)); peak = c[k] / len(a)
    d = max(0, t_ts + guess - search) + k / sr - t_ts
    log(f"xcorr D={d:.3f}s peak={peak:.2f} (guess {guess:.2f})")
    return d if peak > 0.3 else None

def media_duration(path):
    r = subprocess.run([FF, "-i", str(path)], capture_output=True, text=True)
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr)
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else None

def guess_offset(other):
    if opt("--offset-guess") is not None: return float(opt("--offset-guess"))
    s = json.loads((W / "ts" / "session.json").read_text())
    dur = media_duration(other) or 0.0
    other_start = other.stat().st_mtime - dur          # file is closed when recording stops
    return s["t0_wall_epoch"] - other_start

def srt_shift(src, dst, d, vdur):
    out = []
    def sec(x):
        h, m, s = x.replace(",", ".").split(":"); return int(h) * 3600 + int(m) * 60 + float(s)
    def fmt(t):
        h, r = divmod(max(0.0, t), 3600); m, s = divmod(r, 60); return ("%02d:%02d:%06.3f" % (h, m, s)).replace(".", ",")
    for blk in Path(src).read_text(encoding="utf-8").strip().split("\n\n"):
        m = re.search(r"(\d\d:\d\d:\d\d,\d\d\d) --> (\d\d:\d\d:\d\d,\d\d\d)", blk)
        if not m: continue
        a, b = sec(m.group(1)) + d, sec(m.group(2)) + d
        if b <= 0 or (vdur is not None and a >= vdur): continue
        text = blk.split("\n", 2)[2] if blk.count("\n") >= 2 else ""
        out.append(f"{len(out) + 1}\n{fmt(a)} --> {fmt(b)}\n{text}\n")
    Path(dst).write_text("\n".join(out), encoding="utf-8")

def main():
    ts_mp4 = concat_ts()
    d, video = 0.0, ts_mp4
    if OTHER:
        g = guess_offset(OTHER); x = xcorr_offset(OTHER, ts_mp4, g)
        if x is None: log(f"xcorr failed; using the guessed offset {g:.2f}s (expect ~1 s error)")
        d, video = (g if x is None else x), OTHER
    vdur = media_duration(video)
    hs = []
    hl = W / "highlights.jsonl"
    if hl.exists():
        seen = {}
        for line in hl.read_text(encoding="utf-8").splitlines():
            try: h = json.loads(line)
            except Exception: continue
            if h.get("kind") == "warning": continue
            seen[h["id"]] = h
        hs = [{"t": round(h["t"] + d, 1), "tag": h["tag"], "label": h["label"], "comment": h.get("comment", "")}
              for h in sorted(seen.values(), key=lambda x: x["t"])]
        keep = [h for h in hs if h["t"] >= 0 and (vdur is None or h["t"] <= vdur - 1)]
        if len(keep) != len(hs): log(f"dropped {len(hs) - len(keep)} highlight(s) outside {video.name} (0..{vdur})")
        hs = keep
    (OUT / "highlights.json").write_text(json.dumps({"title": TITLE, "video": video.name, "offset_s": round(d, 3),
                                                     "highlights": hs}, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"highlights.json: {len(hs)} items, offset {d:.3f}s, video={video.name}")
    # transcript: rebuilt from transcript/w*.json (the per-window files), not from the transcript.srt read model
    lines = []
    for f in sorted((W / "transcript").glob("w*.json")):
        try: lines += json.loads(f.read_text(encoding="utf-8")).get("segments", [])
        except Exception: pass
    if lines:
        def ts(t):
            h, r = divmod(max(0.0, t), 3600); m, s_ = divmod(r, 60); return ("%02d:%02d:%06.3f" % (h, m, s_)).replace(".", ",")
        raw = OUT / ".transcript_raw.srt"
        raw.write_text("\n".join(f"{i}\n{ts(l['t'])} --> {ts(l['end'])}\n{l['text']}\n" for i, l in enumerate(sorted(lines, key=lambda l: l["t"]), 1)), encoding="utf-8")
        srt_shift(raw, OUT / "transcript.srt", d, vdur); raw.unlink(); log(f"transcript.srt written ({len(lines)} lines)")

main()
