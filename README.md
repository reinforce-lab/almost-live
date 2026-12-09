# Almost Live

**English** | [日本語](README.ja.md)

**Watch a live online event like a DVR — pause it, rewind it, and catch up — on your iPad or another Mac, while it is still going on. A live transcript and short AI highlight notes show you where to jump back to.**

![Almost Live architecture: a Mac records the event into 4-second segments, serves them over Tailscale, and your iPad plays them with pause / rewind / go-live, a transcript and highlight notes](docs/architecture.svg)

## What is this for?

You are attending an online talk or meetup (Google Meet, Zoom, YouTube Live, …) and you want to:

- step away for a few minutes and **pick up where you left off**,
- **rewind** 30 seconds because you missed a slide,
- talk about what you just saw, then **skip ahead back to live**,
- see **what happened while you were away** (transcript + "must see" / "fun" / "skip" notes) and jump straight to it.

Almost Live does this with one Mac that plays the event and records it, and any device with a browser to watch.

## How it works

| Part | What it does |
|---|---|
| `zseg` (Swift) | Records the Mac's main display and system audio with ScreenCaptureKit, and writes self-contained **4-second fMP4 segments** (H.264 / AAC) with AVAssetWriter. If it crashes, it is restarted and continues in a new run folder. |
| `zserve` (Python, stdlib only) | Serves an **HLS EVENT playlist** generated from the segment folder on every request, plus the viewer page. |
| viewer (`tools/web`) | hls.js player with pause / ±10 s / ±60 s / **Go live**, "how far behind live" display, a timeline with highlight markers, and transcript / highlight panels you can click to jump. Safari can also open `live.m3u8` directly as a fallback. English / Japanese UI. |
| `ztrans` (Python) | Near-live transcript with **mlx-whisper** on the Mac's GPU, in 60-second windows. |
| `zhl` (Python) | Every 5 minutes, asks **Claude** (via the Claude Code CLI) for 0–3 short highlight notes from the new part of the transcript. Optional. |
| `zpost` (Python) | After the event: joins the segments into one `recording.mp4`, and exports `highlights.json` / `transcript.srt`. Can align them to another recording of the same event by audio cross-correlation. |

The segment files are the single source of truth. The playlist, timeline and health information are always rebuilt from them, so any process can restart at any time without losing anything.

Measured on a MacBook Air (M4) during a 2.5-hour test: about **20 s** from the screen to the viewer, about 5 % CPU and 50 MB of memory for the capture, transcript about 45 s behind live on average, no thermal throttling.

## Requirements

- **A Mac with Apple Silicon** to play and record the event (tested on an M4 MacBook Air with macOS 27; recent macOS versions with ScreenCaptureKit audio capture should work but are untested).
  - While recording, this Mac should only show the event: Almost Live records **the whole main display and all system audio**.
- **Screen & System Audio Recording permission** (System Settings → Privacy & Security) for the terminal app you start Almost Live from. macOS asks on the first start; restart the terminal after allowing it.
- Xcode Command Line Tools (`swiftc`), `tmux`, `ffmpeg`, `curl`.
- Python 3.10+ with **`mlx-whisper`** and `numpy` (a venv is recommended). The Whisper model (~1.6 GB) is downloaded on first use.
- Optional: **Tailscale** on the Mac and on your viewing devices, to watch from them safely. Without it, the server listens on `127.0.0.1` only (set `AL_BIND` to change that).
- Optional: the **Claude Code CLI** (`claude`), logged in, for highlight notes.
- Optional, for the tests: Node.js 22+ and Google Chrome.
- Disk: about 1 GB per hour of recording.

## Setup

```sh
git clone https://github.com/reinforce-lab/almost-live.git
cd almost-live

# capture tool
./almost-live build                     # -> bin/zseg

# transcript (example with a venv)
python3 -m venv ~/.venvs/almost-live
~/.venvs/almost-live/bin/pip install mlx-whisper numpy

# settings
cp config.example.env config.env
#   AL_PYTHON=~/.venvs/almost-live/bin/python   (use the full path)
#   AL_LANG=en        (or ja, ... ; empty = auto-detect)
#   AL_EVENT_NAME="My meetup"   AL_HL_LANG=English
```

Brew users: `brew install tmux ffmpeg`.

## Usage

1. On the recording Mac, open the event in a browser, maximized and in front.
2. Start recording until a given time (`HH:MM` today, `+SECONDS`, or a Unix time):

   ```sh
   ./almost-live start ~/almost-live-work/my-event 21:15
   ./almost-live status        # segments should increase; last_segment_age_s < 8
   ```

3. On your iPad or other Mac, open `http://<recording Mac's Tailscale name or IP>:8765/` in a browser and press **Unmute** once.
   - Pause, rewind, click a highlight or a transcript line to jump there, **Go live** (or the `L` key) to catch up.
   - "Live −m:ss" shows how far behind live you are. Optional: "Pause when this window loses focus".
   - Fallback: open `http://…:8765/live.m3u8` directly in Safari.
4. Recording stops by itself at the end time (or `./almost-live stop`). The server keeps serving, so the page now plays the whole recording. `./almost-live kill` stops everything.
5. Export:

   ```sh
   ./almost-live post ~/almost-live-work/my-event
   # -> my-event/export/recording.mp4, highlights.json, transcript.srt
   ./almost-live post ~/almost-live-work/my-event --align ~/Movies/other-recording.mp4
   # -> highlights / transcript shifted to the other recording's time
   ```

Work folder layout: `ts/` (segments — the source of truth), `transcript/` (one JSON per minute), `highlights.jsonl`, `state/` (heartbeats, viewer position), `logs/` (including `metrics.csv` every 30 s).

## Configuration

All settings are environment variables (or `config.env`); see [`config.example.env`](config.example.env). The most important ones:

| Variable | Default | Meaning |
|---|---|---|
| `AL_PYTHON` | `python3` | Python with mlx-whisper and numpy |
| `AL_LANG` | (auto) | Speech language for Whisper (`ja`, `en`, …) |
| `AL_PORT` / `AL_BIND` | `8765` / localhost + Tailscale IP | Viewer server |
| `AL_HIGHLIGHTS` | `1` | `0` disables AI highlight notes |
| `AL_EVENT_NAME`, `AL_HL_LANG` | `online event`, `English` | Context and language of the notes |
| `AL_SEG_SEC`, `AL_FPS`, `AL_VBR` | `4`, `15`, `1800000` | Segment length, frame rate, video bitrate |

## Tests

```sh
./test/fault-test.sh                          # ~5 min: crash/restart, static screen + silence, clean stop -> PASS/FAIL
python3 test/tscheck.py <workdir>/ts --decode --wall   # check any recording
node test/verify_timeshift.mjs http://127.0.0.1:8765/ --pause 120   # drives the viewer in headless Chrome
```

## Limitations and notes

- One Mac does one job: it cannot be the viewing device at the same time, because the viewer's audio and picture would be recorded too. Watch on another device.
- The transcript appears about a minute behind live; nothing is shown during silence. Proper nouns are often misrecognized.
- Highlight notes send the transcript text to Claude through your own Claude Code login.
- Respect the event's rules and other participants' privacy: record only when you are allowed to.

Design notes: [docs/DESIGN.md](docs/DESIGN.md).

## License

MIT — see [LICENSE](LICENSE). `tools/web/hls.min.js` is hls.js (Apache-2.0); see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
