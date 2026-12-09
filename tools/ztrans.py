#!/usr/bin/env python3
"""ztrans.py <workdir> : near-live transcription of zseg segments with mlx-whisper (model kept resident).

Windows of 60 s media time: window W covers [W, W+60). Audio [W-5, W+65) is decoded (5 s context each side);
only whisper segments whose start falls in [W, W+60) are kept -> no duplicates, no holes.
A window is processed once live media end >= W+66. After ENDED, the last partial window is processed and we exit.
Output: <workdir>/transcript/wNNNNNN.json  (atomic; source of truth for the transcript, rebuildable by re-running)
        <workdir>/state/ztrans.json       (heartbeat)
        <workdir>/transcript.srt          (read model, rewritten after each window)
env: AL_LANG (e.g. ja, en; unset = auto-detect), AL_WHISPER_MODEL (default mlx-community/whisper-large-v3-turbo),
     AL_SILENCE_RMS (default 0.002), AL_FFMPEG (default ffmpeg on PATH)
"""
import json, os, re, subprocess, sys, time, datetime
from pathlib import Path
import numpy as np

WORK = Path(sys.argv[1]).expanduser().resolve()
TS, TR, ST = WORK / "ts", WORK / "transcript", WORK / "state"
TR.mkdir(parents=True, exist_ok=True); ST.mkdir(parents=True, exist_ok=True)
LANG = os.environ.get("AL_LANG") or None   # None = whisper auto-detect
MODEL = os.environ.get("AL_WHISPER_MODEL", "mlx-community/whisper-large-v3-turbo")
WIN, CTX, SR = 60, 5, 16000
SILENCE_RMS = float(os.environ.get("AL_SILENCE_RMS", "0.002"))
NAME = re.compile(r"^s(\d{6})_t(\d{10})_d(\d{5})\.m4s$")
FFMPEG = os.environ.get("AL_FFMPEG", "ffmpeg")

def log(*a): print(datetime.datetime.now().strftime("[%H:%M:%S]"), *a, flush=True)

def atomic_json(p, obj):
    tmp = p.with_name("." + p.name + ".tmp"); tmp.write_text(json.dumps(obj, ensure_ascii=False)); os.replace(tmp, p)

def scan():
    out = []  # (run, t, d, path)
    if not TS.exists(): return out
    for rd in sorted(p for p in TS.iterdir() if p.is_dir() and p.name.startswith("run")):
        if not (rd / "init.mp4").exists(): continue
        for f in sorted(os.listdir(rd)):
            m = NAME.match(f)
            if m: out.append((rd.name, int(m.group(2)) / 1000, int(m.group(3)) / 1000, rd / f))
    return out

def audio_range(segs, a, b):
    """float32 mono 16 kHz for media time [a, b); holes are zeros."""
    buf = np.zeros(int((b - a) * SR), dtype=np.float32)
    sel = [s for s in segs if s[1] < b and s[1] + s[2] > a]
    groups = []
    for s in sel:  # consecutive segments of the same run without gaps -> one decode
        if groups and groups[-1][-1][0] == s[0] and abs(groups[-1][-1][1] + groups[-1][-1][2] - s[1]) < 0.1: groups[-1].append(s)
        else: groups.append([s])
    for g in groups:
        tmp = WORK / "state" / ".ztrans-cat.mp4"
        with open(tmp, "wb") as o:
            o.write((TS / g[0][0] / "init.mp4").read_bytes())
            for s in g: o.write(s[3].read_bytes())
        r = subprocess.run([FFMPEG, "-v", "error", "-i", str(tmp), "-vn", "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"], capture_output=True)
        pcm = np.frombuffer(r.stdout, dtype=np.float32)
        start = g[0][1]                      # media time of the group's first sample
        i0 = int(round((start - a) * SR))    # may be negative (group starts before a)
        src0 = max(0, -i0); dst0 = max(0, i0)
        n = min(len(pcm) - src0, len(buf) - dst0)
        if n > 0: buf[dst0:dst0 + n] = pcm[src0:src0 + n]
    tmp = WORK / "state" / ".ztrans-cat.mp4"
    if tmp.exists(): tmp.unlink()
    return buf

def write_srt():
    lines = []
    for f in sorted(TR.glob("w*.json")):
        try: lines += json.loads(f.read_text())["segments"]
        except Exception: pass
    def ts(x): h, r = divmod(x, 3600); m, s = divmod(r, 60); return "%02d:%02d:%06.3f" % (h, m, s)
    out = [f"{i}\n{ts(l['t']).replace('.', ',')} --> {ts(l['end']).replace('.', ',')}\n{l['text']}\n" for i, l in enumerate(lines, 1)]
    tmp = WORK / ".transcript.srt.tmp"; tmp.write_text("\n".join(out), encoding="utf-8"); os.replace(tmp, WORK / "transcript.srt")

def main():
    import mlx_whisper
    log(f"ztrans start work={WORK} lang={LANG} model={MODEL}")
    prev_text = ""
    while True:
        segs = scan(); ended = (TS / "ENDED").exists()
        live_end = max((s[1] + s[2] for s in segs), default=0.0)
        W = 0
        while (TR / f"w{W:06d}.json").exists(): W += WIN
        ready = live_end >= W + WIN + CTX + 1 or (ended and W < live_end)
        hb = {"at": time.time(), "next_W": W, "live_end": live_end, "ended": ended, "status": "idle"}
        if not ready:
            if ended and W >= live_end:
                write_srt(); hb["status"] = "done"; atomic_json(ST / "ztrans.json", hb); log("all windows done; exit"); return
            atomic_json(ST / "ztrans.json", hb); time.sleep(10); continue
        a, b = max(0.0, W - CTX), min(W + WIN + CTX, live_end)
        t0 = time.time()
        audio = audio_range(segs, a, b)
        rms = float(np.sqrt(np.mean(audio ** 2))) if len(audio) else 0.0
        kept, dropped = [], 0
        if rms > 1e-4:
            res = mlx_whisper.transcribe(audio, path_or_hf_repo=MODEL, language=LANG, verbose=None,
                                         condition_on_previous_text=False, initial_prompt=prev_text[-200:] or None)
            for s in res.get("segments", []):
                st = a + float(s["start"]); en = a + float(s["end"]); txt = s["text"].strip()
                if not (W <= st < W + WIN and txt): continue
                seg_audio = audio[int((st - a) * SR):max(int((en - a) * SR), int((st - a) * SR) + 1)]
                srms = float(np.sqrt(np.mean(seg_audio ** 2))) if len(seg_audio) else 0.0
                if srms < SILENCE_RMS: dropped += 1; continue   # whisper hallucination on silence ("Thank you.")
                kept.append({"t": round(st, 2), "end": round(min(en, b), 2), "text": txt})
        proc = time.time() - t0
        atomic_json(TR / f"w{W:06d}.json", {"W": W, "a": a, "b": b, "rms": round(rms, 5), "processed_at": time.time(),
                                             "proc_s": round(proc, 2), "dropped_silent": dropped, "model": MODEL, "lang": LANG, "segments": kept})
        if kept: prev_text = " ".join(k["text"] for k in kept)
        write_srt()
        hb.update(status="processed", last_W=W, proc_s=round(proc, 2), lag_s=round(live_end - (W + WIN), 1))
        atomic_json(ST / "ztrans.json", hb)
        log(f"W={W} [{a:.0f},{b:.0f}) rms={rms:.4f} lines={len(kept)} dropped={dropped} proc={proc:.1f}s live_end={live_end:.0f}")

if __name__ == "__main__":
    main()
