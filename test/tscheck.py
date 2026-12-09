#!/usr/bin/env python3
"""tscheck.py <tsdir> [--decode] [--wall]
Checks a zseg output dir (G0/G2 gate):
  - per segment: filename t/d vs fMP4 contents (tfdt + trun sample durations, per track)
  - continuity: t[i+1] == t[i] + d[i] within a run (tolerance 1 frame), gaps listed
  - A/V: boundary mismatch per segment (info only: segment-cut phase, not sync) and drift = mean(last10)-mean(first10) (<=100ms)
  - durations: min/max/mean, count outside [3.5, 4.5]
  - --decode: concat init+segments per run and decode with ffmpeg (-v error), count errors
  - --wall: compare total media duration with wall clock (session t0 .. ENDED mtime)
Prints a JSON summary on the last line; exit 0 if PASS.
"""
import json, os, re, struct, subprocess, sys, pathlib

NAME = re.compile(r"s(\d{6})_t(\d{10})_d(\d{5})\.m4s$")

def boxes(b, off=0, end=None):
    end = len(b) if end is None else end
    while off + 8 <= end:
        size, typ = struct.unpack(">I4s", b[off:off + 8]); hdr = 8
        if size == 1: size = struct.unpack(">Q", b[off + 8:off + 16])[0]; hdr = 16
        if size == 0: size = end - off
        yield typ.decode("latin1"), off, off + hdr, off + size
        off += size

def find(b, path, off=0, end=None):
    out = []
    for typ, s, body, e in boxes(b, off, end):
        if typ == path[0]:
            if len(path) == 1: out.append((s, body, e))
            else: out += find(b, path[1:], body, e)
    return out

def init_info(b):
    """track_id -> (timescale, handler)"""
    info = {}
    for s, body, e in find(b, ["moov", "trak"]):
        tkhd = find(b, ["tkhd"], body, e)[0]; v = b[tkhd[1]]
        tid = struct.unpack(">I", b[tkhd[1] + (20 if v == 1 else 12): tkhd[1] + (24 if v == 1 else 16)])[0]
        mdhd = find(b, ["mdia", "mdhd"], body, e)[0]; v = b[mdhd[1]]
        ts = struct.unpack(">I", b[mdhd[1] + (20 if v == 1 else 12): mdhd[1] + (24 if v == 1 else 16)])[0]
        hdlr = find(b, ["mdia", "hdlr"], body, e)[0]
        info[tid] = (ts, b[hdlr[1] + 8: hdlr[1] + 12].decode())
        # default sample duration from mvex/trex
    trex = {}
    for s, body, e in find(b, ["moov", "mvex", "trex"]):
        tid, _, dur = struct.unpack(">III", b[body + 4: body + 16])
        trex[tid] = dur
    return info, trex

def seg_info(b, info, trex):
    """returns {handler: (start_sec, dur_sec, samples)}"""
    res = {}
    for s, body, e in find(b, ["moof", "traf"]):
        tfhd = find(b, ["tfhd"], body, e)[0]
        flags = int.from_bytes(b[tfhd[1] + 1: tfhd[1] + 4], "big")
        tid = struct.unpack(">I", b[tfhd[1] + 4: tfhd[1] + 8])[0]
        p = tfhd[1] + 8
        if flags & 0x1: p += 8
        if flags & 0x2: p += 4
        def_dur = trex.get(tid, 0)
        if flags & 0x8: def_dur = struct.unpack(">I", b[p:p + 4])[0]
        tfdt = find(b, ["tfdt"], body, e)[0]; v = b[tfdt[1]]
        base = struct.unpack(">Q" if v == 1 else ">I", b[tfdt[1] + 4: tfdt[1] + (12 if v == 1 else 8)])[0]
        total, n = 0, 0
        for ts_, tb, te in find(b, ["trun"], body, e):
            fl = int.from_bytes(b[tb + 1: tb + 4], "big"); cnt = struct.unpack(">I", b[tb + 4: tb + 8])[0]; q = tb + 8
            if fl & 0x1: q += 4
            if fl & 0x4: q += 4
            for _ in range(cnt):
                d = def_dur
                if fl & 0x100: d = struct.unpack(">I", b[q:q + 4])[0]; q += 4
                if fl & 0x200: q += 4
                if fl & 0x400: q += 4
                if fl & 0x800: q += 4
                total += d; n += 1
        ts, h = info[tid]
        res[h] = (base / ts, total / ts, n)
    return res

def main():
    a = sys.argv[1:]; ts = pathlib.Path(a[0]); do_decode = "--decode" in a; do_wall = "--wall" in a
    runs = sorted(p for p in ts.iterdir() if p.is_dir() and p.name.startswith("run"))
    problems, durs, avmax, gaps, segs_total, prev_end = [], [], 0.0, [], 0, None
    avdiffs = []
    decode_err = 0; last_end = 0.0
    for run in runs:
        init = (run / "init.mp4").read_bytes(); info, trex = init_info(init)
        files = sorted(f for f in run.iterdir() if NAME.match(f.name))
        for i, f in enumerate(files):
            m = NAME.match(f.name); t, d = int(m.group(2)) / 1000, int(m.group(3)) / 1000
            si = seg_info(f.read_bytes(), info, trex); segs_total += 1
            vid = si.get("vide"); aud = si.get("soun")
            if not vid: problems.append(f"{run.name}/{f.name}: no video"); continue
            if abs(vid[0] - t) > 0.0015 or abs(vid[1] - d) > 0.0015: problems.append(f"{run.name}/{f.name}: name t/d {t}/{d} != tfdt {vid[0]:.4f}/{vid[1]:.4f}")
            if aud:
                sd = (aud[0] + aud[1]) - (vid[0] + vid[1]); avdiffs.append(sd); av = abs(sd); avmax = max(avmax, av) if i < len(files) - 1 else avmax
            else: problems.append(f"{run.name}/{f.name}: no audio")
            if i < len(files) - 1: durs.append(d)
            if prev_end is not None:
                g = t - prev_end
                if abs(g) > 0.07: gaps.append({"at": f"{run.name}/{f.name}", "gap_s": round(g, 3), "new_run": i == 0})
            prev_end = t + d; last_end = prev_end
        if do_decode and files:
            cat = ts / f".decode-{run.name}.mp4"
            with open(cat, "wb") as o:
                o.write(init)
                for f in files: o.write(f.read_bytes())
            r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(cat), "-fps_mode", "passthrough", "-enc_time_base:v", "1/90000", "-f", "null", "-"], capture_output=True, text=True)
            errs = [l for l in r.stderr.splitlines() if l.strip()]
            decode_err += len(errs) + (1 if r.returncode else 0)
            if errs: problems.append(f"decode {run.name}: {errs[:3]}")
            cat.unlink()
    out = {"runs": len(runs), "segments": segs_total, "media_end_s": round(last_end, 3),
           "dur_min": min(durs, default=0), "dur_max": max(durs, default=0),
           "dur_mean": round(sum(durs) / len(durs), 3) if durs else 0,
           "dur_out_of_3.5_4.5": sum(1 for d in durs if not 3.5 <= d <= 4.5),
           "gaps": gaps, "av_boundary_max_ms": round(avmax * 1000, 1),
           "av_drift_ms": round((sum(avdiffs[-10:]) / len(avdiffs[-10:]) - sum(avdiffs[:10]) / len(avdiffs[:10])) * 1000, 1) if avdiffs else None, "decode_errors": decode_err if do_decode else None,
           "problems": problems[:20], "problem_count": len(problems)}
    if do_wall and (ts / "ENDED").exists():
        s = json.loads((ts / "session.json").read_text())
        wall = os.path.getmtime(ts / "ENDED") - s["t0_wall_epoch"]
        out["wall_s"] = round(wall, 2); out["media_vs_wall_s"] = round(last_end - wall, 2)
    ok = (not problems and not [g for g in gaps if not g["new_run"]] and out["dur_out_of_3.5_4.5"] == 0
          and abs(out["av_drift_ms"] or 0) <= 100 and (not do_wall or abs(out.get("media_vs_wall_s", 0)) <= 2))
    out["result"] = "PASS" if ok else "FAIL"
    print(json.dumps(out, ensure_ascii=False))
    sys.exit(0 if ok else 1)

main()
