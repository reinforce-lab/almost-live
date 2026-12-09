# Almost Live — design notes

This is the design the code follows, with the numbers it was tested against.

## 1. Goal and the one hard constraint

Goal: while an online event is playing and being recorded on one Mac, people watch it on other devices with
pause / rewind / go-live, a near-live transcript and short highlight notes. After the event there is one
recording plus the notes.

Hard constraint: **the recording Mac cannot also be the viewing device.** Almost Live records the whole main display
and all system audio, so a time-shifted player on the same Mac would be recorded into the very stream it plays
(audio mixed with the live audio, picture covering the event). The recording Mac only shows the event; viewing
happens on an iPad or another Mac. Isolating capture from viewing on one Mac (a virtual display plus a per-process
audio tap, or a VM that records inside itself) is possible future work, not part of this design.

## 2. Architecture

```
 event in a browser ──screen+audio──▶ zseg ──▶ ts/runNN/{init.mp4, s*.m4s}   (source of truth)
                                                  │
                     ┌────────────────────────────┼─────────────────────────────┐
                     ▼                            ▼                             ▼
              ztrans (mlx-whisper)          zserve (HTTP)                 zpost (after the event)
              transcript/wNNNNNN.json        /live.m3u8  generated         recording.mp4
                     │                       /seg/...    on every request   highlights.json
                     ▼                       /timeline.json /state.json     transcript.srt
              zhl (claude -p)                /transcript.json /highlights.json
              highlights.jsonl  ───────────▶ POST /pos → state/viewer_pos.json
                                                  │
                                                  ▼  HLS over Tailscale
                                     viewer page on iPad / another Mac (hls.js)
```

### One time axis

Media time `t` = seconds since the recording started (`t = host PTS − t0`). Every artifact uses it: segment names
(`s{seq:06}_t{ms:010}_d{ms:05}.m4s`), the `tfdt` inside each segment, transcript lines, highlight notes, the viewer's
reported position. `ts/session.json` maps `t` to wall-clock time (`t0_wall_epoch`). If the capture restarts, the new
run continues on the same axis (a gap, never an overlap) and the playlist inserts `EXT-X-DISCONTINUITY` + a new
`EXT-X-MAP`.

### Source of truth vs. read models

| Thing | Kind | Rebuilt from |
|---|---|---|
| `ts/runNN/*.m4s`, `init.mp4`, `session.json`, `ENDED` | **source of truth** | — |
| `live.m3u8`, `/timeline.json`, `/state.json` | read model (never stored) | directory scan per request |
| `transcript/wNNNNNN.json`, `transcript.srt` | derived, re-creatable | re-run `ztrans` on the segments |
| `highlights.jsonl` | its own source of truth (the model's judgement), append-only | — |
| `state/*.json` (heartbeats, viewer position) | ephemeral | — |

Segments are written to a temporary name and renamed when complete, so readers never see half a file. Nothing holds
state in memory that cannot be rebuilt from files: any process can be restarted at any time.

## 3. Components and choices

- **Capture (`zseg`, Swift).** ScreenCaptureKit `SCStream` (main display, 15 fps, NV12; 48 kHz stereo audio, excluding
  its own process) → `AVAssetWriter` with `outputFileTypeProfile = .mpeg4AppleHLS` and
  `preferredOutputSegmentInterval = 4 s`; the delegate receives each fMP4 segment. H.264 High, ~1.8 Mbit/s,
  keyframe every 2 s, no B-frames; AAC 128 kbit/s. SCStream sends no frames while the screen is static, so the last
  frame is repeated (every 2 frame intervals) to keep segments 4 s long; audio gaps are filled with silence.
  `SIGINT`/`SIGTERM` or `--until` → finish writing, write `ENDED`, exit 0. `zseg-run.sh` restarts it on abnormal exit
  (gives up after 4 starts in 10 minutes and writes `GAVE_UP`).
- **Segment length 4 s.** Short enough for ~20 s glass-to-glass delay with a 3-segment live offset, long enough to
  keep the playlist small for a 3-hour event.
- **Server (`zserve`, Python stdlib).** `ThreadingHTTPServer`; binds to 127.0.0.1 and the Tailscale IPv4 only.
  EVENT playlist with `PROGRAM-DATE-TIME`; `ENDLIST` once `ENDED` exists, so the same URL becomes a full recording.
- **Player.** hls.js (vendored, no CDN) with `liveMaxLatencyDurationCount: Infinity` so a paused viewer is never
  pulled back to live, `liveSyncDurationCount: 3`, 5 minutes of back buffer. All seeks are clamped to
  `[seekable.start + 0.2 s, live edge − 1 s]`. Safari's native HLS on `live.m3u8` is the fallback.
- **Transcript (`ztrans`).** mlx-whisper (`whisper-large-v3-turbo`) kept resident. Window `W` covers `[W, W+60)`:
  audio `[W−5, W+65)` is decoded and only lines starting inside the window are kept (no duplicates, no holes). The
  previous window's text is the prompt. Lines from near-silent audio (RMS < 0.002) are dropped, which removes Whisper's
  typical hallucinations ("Thank you.") during silence.
- **Highlights (`zhl`).** Every 5 minutes, the new transcript lines (+2 minutes of context) go to `claude -p` with no
  tools; the answer is 0–3 items `{t, tag ∈ must|fun|skip|intro|next, label, comment}`. `t` must match (or snap within
  5 s to) a line start. If no segment has arrived for 60 s, a warning item is appended instead.
- **Health.** `/state.json`: age of the newest segment (red banner > 20 s), transcript lag = live edge − the position
  ztrans has *processed* (yellow banner > 300 s; measured from processing, not from the last line, so silence is not
  reported as lag), heartbeats, disk, last viewer position.
- **Export (`zpost`).** Stream-copy concatenation per run, then joined. Optional alignment to another recording by
  audio cross-correlation (4 kHz mono, 120 s window, ±30 s search) at 600 s after the later of the two starts; items
  outside the other recording are dropped.

## 4. Requirements

Functional:

| ID | Requirement |
|---|---|
| F1 | Continuous 4 s segments from start to end, including static screens and silence |
| F2 | Abnormal exit → restart within 10 s; the playlist stays playable across restarts |
| F3 | Playlist generated from the directory on every request; no state outside files |
| F4 | Viewer opens at the live edge and can go back to the start |
| F5 | Pause lasts indefinitely; resume continues from the same position (no jump to live) |
| F6 | "Go live" (button / `L`) within 3 s; "behind live" shown at all times |
| F7 | ±10 s / ±60 s skip (`←/→`, `Shift+←/→`), `Space` play/pause |
| F8 | Highlight panel (newest first, time, "n min ago", tag, label, comment); click → `t − 5 s` |
| F9 | Transcript panel with times and a text filter; click → `t − 1 s` |
| F10 | Timeline with highlight markers, current position and live edge |
| F11 | Health banners (segments stalled, transcript lagging) |
| F12 | Viewer posts its position every 5 s (`/pos`) so a companion can ask "where are you?" |
| F13 | Optional auto-pause when the window loses focus |
| F14 | After the event: one recording file + highlights + transcript |

Non-functional (target / minimum):

| Item | Target | Minimum |
|---|---|---|
| Segment duration | 4.0 s | each 3.5–4.5 s (except the last) |
| Screen → viewer delay | ~16 s | ≤ 30 s |
| Go live | ≤ 2 s | ≤ 5 s |
| Jump accuracy (highlight / transcript) | ≤ 1 s | ≤ 2 s |
| Transcript delay | ≤ 2 min | ≤ 4 min |
| Highlight delay | ≤ 7 min | ≤ 12 min |
| Unattended run | 2.5 h | ≤ 1 restart |
| Continuity | no gaps except at restarts; media vs wall clock ≤ 2 s / 2 h | same |
| A/V drift at the end | ≤ 100 ms | ≤ 200 ms |
| Capture load | CPU ≤ 10 %, RSS growth ≤ 50 MB / 2 h | CPU ≤ 20 % |
| Simultaneous viewers | 2 | 1 |

Disk: ~0.9 GB per hour for segments, the same again for the exported `recording.mp4`. Memory: mlx-whisper ~2 GB.

## 5. Verification

The design was verified in four gates on a MacBook Air (M4, macOS 27) before first use:

| Gate | What | Result |
|---|---|---|
| G0 capture alone (10 min) | kill -9 → restart; 70 s static screen + silence; SIGINT stop; `tscheck --decode --wall` | restart in 2 s; segments 3.92–4.13 s; 0 decode errors; drift −6 ms |
| G1 viewer (headless Chrome, `verify_timeshift.mjs`) | start, delay, 120 s pause/resume, go live, jumps, seek to t=0, `/pos` | delay 20.6 s; resume at the same position; go live 0.26 s; jump error ≤ 1.3 s |
| G2 2.5 h soak with everything running | segments, decode, drift, load, heat, two viewer checks, export | 2,265 segments, 0 gaps, 0 restarts, 0 decode errors, drift 28.7 ms, media vs wall 0.01 s; zseg ~5 % CPU / ≤ 52 MB; transcript lag avg 44 s; no thermal warning; alignment offset identical at 4 points over 2.5 h |
| G3 a person with real devices | iPad + another Mac over Tailscale, audio, auto-pause, banners | pass; found and fixed: transcript "lag" reported during silence |

Lessons that are now in the code or the tests:

- `tmux -t name` is a prefix match: always use `-t "=name"`.
- tmux windows do not inherit the caller's environment: pass settings with `-e`.
- `ffmpeg … -f null -` rounds timestamps to the guessed frame rate and reports false "non monotonically increasing
  dts" on variable-frame-rate captures; decode with `-fps_mode passthrough -enc_time_base:v 1/90000`.
- ScreenCaptureKit can transiently report "no display" right at start-up (seen once); the restart wrapper
  recovers in ~3 s, leaving an empty `run01/` that every reader ignores.
- Chrome refuses autoplay of *unmuted* video without a user gesture even with `--autoplay-policy=…`; the viewer starts
  muted and has an Unmute button.

## 6. Degradation

| Level | State | What still works |
|---|---|---|
| L0 | everything | full experience |
| L1 | highlights stop | transcript + video |
| L2 | transcript stops | video with pause / rewind / live |
| L3 | server or player trouble | open `live.m3u8` directly in Safari |
| L4 | capture gave up (`GAVE_UP`) | nothing live; whatever was recorded is still playable and exportable |

Do not repair during an event; step down a level and fix afterwards.
