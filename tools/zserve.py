#!/usr/bin/env python3
"""zserve.py <workdir> [--port 8765] [--bind 127.0.0.1,<tailscale-ip>]
env: AL_PORT, AL_BIND (comma separated). Default bind: 127.0.0.1 + this Mac's Tailscale IPv4 (if Tailscale is running).
Time-shift viewing server. Stdlib only. State lives in files; every response is derived from them.

<workdir>/ts/            zseg output (source of truth): session.json, runNN/init.mp4, runNN/s*_t*_d*.m4s, ENDED
<workdir>/transcript/    ztrans output: wNNNNNN.json
<workdir>/highlights.jsonl  zhl output (append-only)
<workdir>/state/         viewer_pos.json (written here), ztrans.json / zhl.json heartbeats (written by workers)

GET  /                 -> web/viewer.html          GET /hls.min.js -> web/hls.min.js
GET  /live.m3u8        -> HLS EVENT playlist generated from the ts dir on every request
GET  /seg/runNN/<f>    -> init.mp4 / segment
GET  /timeline.json    -> runs with playlist offsets (t <-> playlist time mapping)
GET  /state.json       -> health
GET  /transcript.json  -> all transcript lines [{t,end,text}]
GET  /highlights.json  -> highlights (latest version per id)
POST /pos              -> {t, paused, device} -> state/viewer_pos.json
"""
import json, math, os, re, shutil, subprocess, sys, threading, time, datetime
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path

NAME = re.compile(r"^s(\d{6})_t(\d{10})_d(\d{5})\.m4s$")
args = sys.argv[1:]
WORK = Path(args[0]).expanduser().resolve()
PORT = int(args[args.index("--port") + 1]) if "--port" in args else int(os.environ.get("AL_PORT", "8765"))
WEB = Path(__file__).resolve().parent / "web"
TS = WORK / "ts"; TR = WORK / "transcript"; ST = WORK / "state"; HL = WORK / "highlights.jsonl"
ST.mkdir(parents=True, exist_ok=True)

def tailscale_ip():
    for exe in ("tailscale", "/usr/local/bin/tailscale", "/Applications/Tailscale.app/Contents/MacOS/Tailscale"):
        try:
            ip = subprocess.run([exe, "ip", "-4"], capture_output=True, text=True, timeout=5).stdout.split()
            if ip: return ip[0]
        except Exception: pass
    return None

BINDS = args[args.index("--bind") + 1].split(",") if "--bind" in args else os.environ["AL_BIND"].split(",") if os.environ.get("AL_BIND") else ["127.0.0.1"] + ([tailscale_ip()] if tailscale_ip() else [])

def session():
    try: return json.loads((TS / "session.json").read_text())
    except Exception: return None

def scan():
    """[(run, [(seq, t, d, fname)])] sorted; only finalized files (zseg renames .tmp-* into place)."""
    runs = []
    if not TS.exists(): return runs
    for rd in sorted(p for p in TS.iterdir() if p.is_dir() and p.name.startswith("run")):
        if not (rd / "init.mp4").exists(): continue
        segs = []
        for f in os.listdir(rd):
            m = NAME.match(f)
            if m: segs.append((int(m.group(1)), int(m.group(2)) / 1000, int(m.group(3)) / 1000, f))
        segs.sort()
        if segs: runs.append((rd.name, segs))
    return runs

def timeline(runs):
    """Contiguous pieces: playlist time pl_start maps to media time t_start for dur seconds.
    A new piece starts at each run and at any gap > 0.1s (DISCONTINUITY in the playlist)."""
    pieces, pl, prev_end = [], 0.0, None
    for run, segs in runs:
        for i, (seq, t, d, f) in enumerate(segs):
            new = i == 0 or prev_end is None or abs(t - prev_end) > 0.1
            if new: pieces.append({"run": run, "pl_start": round(pl, 3), "t_start": t, "dur": 0.0})
            pieces[-1]["dur"] = round(pieces[-1]["dur"] + d, 3)
            pl += d; prev_end = t + d
    return pieces

def playlist(runs):
    s = session(); t0 = s["t0_wall_epoch"] if s else None
    segs_all = [x for _, segs in runs for x in segs]
    td = max([math.ceil(d) for _, _, d, _ in segs_all] or [4])
    L = ["#EXTM3U", "#EXT-X-VERSION:7", f"#EXT-X-TARGETDURATION:{td}", "#EXT-X-PLAYLIST-TYPE:EVENT",
         f"#EXT-X-MEDIA-SEQUENCE:{segs_all[0][0] if segs_all else 0}", "#EXT-X-INDEPENDENT-SEGMENTS"]
    prev_end = None
    for ri, (run, segs) in enumerate(runs):
        for i, (seq, t, d, f) in enumerate(segs):
            if i == 0:
                if ri > 0: L.append("#EXT-X-DISCONTINUITY")
                L.append(f'#EXT-X-MAP:URI="seg/{run}/init.mp4"')
            elif abs(t - prev_end) > 0.1:
                L.append("#EXT-X-DISCONTINUITY")
            if t0 is not None:
                L.append("#EXT-X-PROGRAM-DATE-TIME:" + datetime.datetime.fromtimestamp(t0 + t).astimezone().isoformat(timespec="milliseconds"))
            L.append(f"#EXTINF:{d:.3f},")
            L.append(f"seg/{run}/{f}")
            prev_end = t + d
    if (TS / "ENDED").exists(): L.append("#EXT-X-ENDLIST")
    return "\n".join(L) + "\n"

def read_json(p, default=None):
    try: return json.loads(Path(p).read_text())
    except Exception: return default

def transcript():
    out = []
    if TR.exists():
        for f in sorted(TR.glob("w*.json")):
            j = read_json(f, {})
            out += j.get("segments", [])
    out.sort(key=lambda x: x["t"])
    return out

def highlights():
    hs = {}
    if HL.exists():
        for line in HL.read_text(encoding="utf-8").splitlines():
            try:
                h = json.loads(line); hs[h.get("id") or f"h-{h['t']}"] = h
            except Exception: pass
    return sorted(hs.values(), key=lambda h: h["t"])

def state(runs):
    now = time.time(); s = session()
    last = runs[-1][1][-1] if runs else None
    live_t = (last[1] + last[2]) if last else None
    last_mtime = os.path.getmtime(TS / runs[-1][0] / last[3]) if last else None
    tr = transcript(); du = shutil.disk_usage(str(WORK))
    zt = read_json(ST / "ztrans.json")
    # lag = how far ztrans's processing is behind live, not the age of the last line
    # (silence produces windows with no lines; that is not lag)
    done_t = max([x for x in ((tr[-1]["end"] if tr else None), ((zt or {}).get("next_W"))) if x is not None], default=None)
    return {"now": now, "session": s, "ended": (TS / "ENDED").exists(),
            "runs": len(runs), "segments": sum(len(x[1]) for x in runs),
            "live_t": live_t, "last_segment_age_s": round(now - last_mtime, 1) if last_mtime else None,
            "transcript_end_t": tr[-1]["end"] if tr else None, "transcript_lines": len(tr),
            "transcript_lag_s": round(live_t - done_t, 1) if (done_t is not None and live_t) else None,
            "ztrans": zt, "zhl": read_json(ST / "zhl.json"),
            "highlights": len(highlights()), "viewer_pos": read_json(ST / "viewer_pos.json"),
            "disk_free_gb": round(du.free / 1e9, 1)}

class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, fmt, *a):
        if not self.path.startswith(("/seg/", "/live.m3u8", "/state.json", "/pos")):
            sys.stderr.write("%s %s\n" % (self.address_string(), fmt % a))
    def send(self, code, body, ctype, cache="no-store"):
        if isinstance(body, str): body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache); self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        if self.command != "HEAD": self.wfile.write(body)
    def do_HEAD(self): self.do_GET()
    def do_GET(self):
        p = self.path.split("?")[0]
        try:
            if p in ("/", "/index.html", "/viewer.html"):
                return self.send(200, (WEB / "viewer.html").read_bytes(), "text/html; charset=utf-8")
            if p == "/hls.min.js":
                return self.send(200, (WEB / "hls.min.js").read_bytes(), "application/javascript", "max-age=3600")
            if p == "/live.m3u8":
                return self.send(200, playlist(scan()), "application/vnd.apple.mpegurl")
            if p.startswith("/seg/"):
                parts = p.split("/")
                if len(parts) == 4 and re.fullmatch(r"run\d{2}", parts[2]) and (parts[3] == "init.mp4" or NAME.match(parts[3])):
                    f = TS / parts[2] / parts[3]
                    if f.exists():
                        return self.send(200, f.read_bytes(), "video/mp4" if parts[3].endswith(".mp4") else "video/iso.segment", "max-age=86400")
                return self.send(404, "not found", "text/plain")
            if p == "/timeline.json":
                runs = scan(); s = session()
                return self.send(200, json.dumps({"session": s, "pieces": timeline(runs), "ended": (TS / "ENDED").exists()}), "application/json")
            if p == "/state.json":
                return self.send(200, json.dumps(state(scan())), "application/json")
            if p == "/transcript.json":
                return self.send(200, json.dumps(transcript(), ensure_ascii=False), "application/json; charset=utf-8")
            if p == "/highlights.json":
                return self.send(200, json.dumps(highlights(), ensure_ascii=False), "application/json; charset=utf-8")
            return self.send(404, "not found", "text/plain")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            try: self.send(500, f"error: {e}", "text/plain")
            except Exception: pass
    def do_POST(self):
        if self.path.split("?")[0] != "/pos": return self.send(404, "not found", "text/plain")
        try:
            n = min(int(self.headers.get("Content-Length", "0")), 4096)
            j = json.loads(self.rfile.read(n) or b"{}")
            rec = {"t": float(j.get("t", 0)), "paused": bool(j.get("paused")), "device": str(j.get("device", ""))[:40],
                   "behind_live_s": j.get("behind_live_s"), "at": time.time(),
                   "at_iso": datetime.datetime.now().astimezone().isoformat(timespec="seconds")}
            tmp = ST / ".viewer_pos.json.tmp"; tmp.write_text(json.dumps(rec)); os.replace(tmp, ST / "viewer_pos.json")
            self.send(204, b"", "text/plain")
        except Exception as e:
            self.send(400, f"bad: {e}", "text/plain")

def serve(addr):
    srv = ThreadingHTTPServer((addr, PORT), H); srv.daemon_threads = True
    print(f"zserve: http://{addr}:{PORT}/  work={WORK}", flush=True)
    srv.serve_forever()

if __name__ == "__main__":
    ths = [threading.Thread(target=serve, args=(a,), daemon=True) for a in BINDS]
    for t in ths: t.start()
    try:
        while True: time.sleep(3600)
    except KeyboardInterrupt:
        pass
