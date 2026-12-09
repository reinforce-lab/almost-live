#!/usr/bin/env python3
# generates docs/architecture.svg (en) and docs/architecture.ja.svg (ja)
import sys
from pathlib import Path
from xml.sax.saxutils import escape as E

L = {
 "en": dict(
  title="Almost Live — pause, rewind and catch up on a live online event, while it is still going on",
  mac="Capture Mac (Apple Silicon, macOS)", dev="Your other devices (iPad, another Mac)",
  ev1="Online event in a browser", ev2="Meet / Zoom / YouTube Live …",
  arr1="screen + audio",
  zs1="zseg — capture", zs2="ScreenCaptureKit → H.264 / AAC", zs3="4-second fMP4 segments",
  seg1="Segment files", seg2="the single source of truth", seg3="(everything else is rebuilt from them)",
  sv1="zserve — server", sv2="HLS playlist + viewer page", sv3="(Python stdlib only)",
  tr1="ztrans — transcript", tr2="mlx-whisper, on-device", tr3="every 60 s",
  hl1="zhl — highlights", hl2="Claude writes short notes", hl3="every 5 min",
  net="HLS over Tailscale", net2="≈ 20 s behind live",
  ctl=["❚❚", "−10s", "+10s", "● Live"], behind="Live −3:20", vtime="Video time 19:42:05",
  hlT="Highlights", trT="Transcript",
  h1="must  New board support", h2="fun  Live demo starts", t1="19:41:58  …and this is the demo board",
  t2="19:42:03  it boots in 300 ms",
  foot="Recording never stops: viewers pause, rewind, jump to a highlight or go back to live on their own device."),
 "ja": dict(
  title="Almost Live ― 配信中のオンラインイベントを、止めて・戻して・追いつきながら見る",
  mac="録画する Mac（Apple Silicon・macOS）", dev="手元の別の端末（iPad・別の Mac）",
  ev1="ブラウザで見ているイベント", ev2="Meet / Zoom / YouTube Live など",
  arr1="画面＋システム音声",
  zs1="zseg ― 録画", zs2="ScreenCaptureKit → H.264 / AAC", zs3="4秒ごとの fMP4 セグメント",
  seg1="セグメントファイル", seg2="唯一の正本", seg3="（ほかはすべてここから作り直せる）",
  sv1="zserve ― 配信", sv2="HLS 配信＋視聴ページ", sv3="（Python 標準ライブラリのみ）",
  tr1="ztrans ― 文字起こし", tr2="mlx-whisper（端末内で処理）", tr3="1分ごと",
  hl1="zhl ― 見どころ", hl2="Claude が実況メモを書く", hl3="5分ごと",
  net="Tailscale 経由の HLS", net2="ライブから約20秒遅れ",
  ctl=["❚❚", "−10s", "+10s", "● ライブへ"], behind="ライブから −3:20", vtime="映像の時刻 19:42:05",
  hlT="実況・見どころ", trT="文字起こし",
  h1="絶対見る  新しいボード対応", h2="面白い  ライブデモ開始", t1="19:41:58 …こちらがデモ用のボードです",
  t2="19:42:03 起動まで300ミリ秒です",
  foot="録画は止まらない。見る側は自分の端末で、止める・戻す・見どころへ飛ぶ・ライブへ戻る、が自由にできる。"),
}

BOLD = ' font-weight="700"'
DASH = ' stroke-dasharray="5 4"'
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', 'Hiragino Sans', 'Noto Sans CJK JP', Helvetica, Arial, sans-serif"

def svg(d):
    o = []
    a = o.append
    W, H = 1120, 560
    a(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" font-family="{FONT}">')
    a('<defs><marker id="ar" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
      '<path d="M0,0 L10,5 L0,10 z" fill="#555"/></marker>'
      '<marker id="arB" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
      '<path d="M0,0 L10,5 L0,10 z" fill="#0a84ff"/></marker></defs>')
    a(f'<rect width="{W}" height="{H}" fill="#ffffff"/>')
    a(f'<text x="{W/2}" y="34" text-anchor="middle" font-size="19" font-weight="700" fill="#1d1d1f">{E(d["title"])}</text>')

    def box(x, y, w, h, fill, stroke, lines, sizes=(15, 13, 12), bold0=True, colors=("#1d1d1f", "#3a3a3c", "#6e6e73"), r=10):
        a(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>')
        n = len(lines); lh = [sizes[min(i, 2)] + 5 for i in range(n)]
        ty = y + (h - sum(lh)) / 2
        for i, t in enumerate(lines):
            ty += lh[i]
            a(f'<text x="{x + w/2}" y="{ty - 5}" text-anchor="middle" font-size="{sizes[min(i, 2)]}"'
              f'{BOLD if (i == 0 and bold0) else ""} fill="{colors[min(i, 2)]}">{E(t)}</text>')

    def arrow(x1, y1, x2, y2, color="#555", mk="ar", dash=False, w=2):
        a(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" stroke-width="{w}"'
          f'{DASH if dash else ""} marker-end="url(#{mk})"/>')

    # --- capture Mac ---
    a('<rect x="20" y="58" width="600" height="440" rx="16" fill="#f5f5f7" stroke="#c7c7cc" stroke-width="1.5"/>')
    a(f'<text x="40" y="86" font-size="15" font-weight="700" fill="#1d1d1f">💻 {E(d["mac"])}</text>')
    box(40, 104, 196, 70, "#ffffff", "#c7c7cc", [d["ev1"], d["ev2"]], sizes=(13, 11.5, 11.5))
    arrow(236, 139, 350, 139)
    a(f'<text x="293" y="128" text-anchor="middle" font-size="11.5" fill="#555">{E(d["arr1"])}</text>')
    box(352, 100, 248, 80, "#fff4e5", "#f0a030", [d["zs1"], d["zs2"], d["zs3"]])
    arrow(476, 180, 476, 214)
    # segment store (stacked files)
    for k in range(3):
        a(f'<rect x="{372 - k*6}" y="{216 + k*6}" width="208" height="64" rx="8" fill="#ffffff" stroke="#f0a030" stroke-width="1.2"/>')
    box(360, 228, 208, 64, "#fffaf2", "#f0a030", [d["seg1"], d["seg2"], d["seg3"]], sizes=(14, 12, 11))
    # three readers
    bx = [(40, "#eef9ee", "#34a853", "tr"), (236, "#f4eefe", "#8e5bd8", "hl"), (432, "#e8f2ff", "#0a84ff", "sv")]
    for x, f, s, k in bx:
        box(x, 360, 172, 86, f, s, [d[k + "1"], d[k + "2"], d[k + "3"]], sizes=(14, 12, 11))
    arrow(400, 298, 126, 356); arrow(440, 298, 322, 356); arrow(500, 298, 518, 356)
    # transcript -> highlights, both -> server
    arrow(212, 403, 232, 403, "#34a853")
    arrow(408, 403, 428, 403, "#8e5bd8")
    a('<path d="M126,446 C126,482 512,482 512,450" fill="none" stroke="#34a853" stroke-width="1.6" stroke-dasharray="5 4" marker-end="url(#ar)"/>')

    # --- network ---
    arrow(604, 403, 776, 403, "#0a84ff", "arB", w=3)
    a(f'<text x="690" y="380" text-anchor="middle" font-size="13" font-weight="700" fill="#0a84ff">{E(d["net"])}</text>')
    a(f'<text x="690" y="426" text-anchor="middle" font-size="12" fill="#0a84ff">{E(d["net2"])}</text>')
    a('<g transform="translate(120,0)">')

    # --- viewer device ---
    a('<rect x="650" y="58" width="330" height="440" rx="16" fill="#f5f5f7" stroke="#c7c7cc" stroke-width="1.5"/>')
    a(f'<text x="668" y="86" font-size="15" font-weight="700" fill="#1d1d1f">📱 {E(d["dev"])}</text>')
    a('<rect x="668" y="100" width="294" height="380" rx="12" fill="#1d1d1f"/>')
    a('<rect x="678" y="110" width="274" height="360" rx="6" fill="#ffffff"/>')
    a('<rect x="688" y="120" width="254" height="128" rx="4" fill="#2c2c2e"/>')
    a('<polygon points="800,164 800,204 832,184" fill="#ffffff" opacity="0.85"/>')
    a(f'<text x="696" y="240" font-size="11" fill="#d1d1d6">{E(d["vtime"])}</text>')
    x = 688
    for i, c in enumerate(d["ctl"]):
        w = 30 if i == 0 else (40 if i < 3 else 74)
        red = i == 3
        a(f'<rect x="{x}" y="256" width="{w}" height="22" rx="4" fill="{"#c0392b" if red else "#ffffff"}" stroke="{"#c0392b" if red else "#c7c7cc"}"/>')
        a(f'<text x="{x + w/2}" y="271" text-anchor="middle" font-size="11" font-weight="600" fill="{"#fff" if red else "#1d1d1f"}">{E(c)}</text>')
        x += w + 5
    a(f'<text x="942" y="296" text-anchor="end" font-size="12" font-weight="700" fill="#1d1d1f">{E(d["behind"])}</text>')
    # timeline with markers
    a('<rect x="688" y="304" width="254" height="14" rx="4" fill="#ececf0" stroke="#d2d2d7"/>')
    a('<rect x="688" y="304" width="190" height="14" rx="4" fill="#d6d6dc"/>')
    for mx, col in ((720, "#c0392b"), (770, "#d68910"), (835, "#2e86c1"), (905, "#c0392b")):
        a(f'<rect x="{mx}" y="306" width="6" height="10" rx="2" fill="{col}"/>')
    a('<rect x="877" y="300" width="2.5" height="22" fill="#0a84ff"/>')
    # panels
    a(f'<text x="690" y="340" font-size="12" font-weight="700" fill="#1d1d1f">{E(d["hlT"])}</text>')
    for i, (t, col) in enumerate(((d["h1"], "#c0392b"), (d["h2"], "#d68910"))):
        y = 348 + i * 26
        a(f'<rect x="688" y="{y}" width="254" height="22" rx="4" fill="#fafafa" stroke="#e5e5ea"/>')
        a(f'<rect x="694" y="{y + 5}" width="6" height="12" rx="2" fill="{col}"/>')
        a(f'<text x="706" y="{y + 15}" font-size="11" fill="#1d1d1f">{E(t)}</text>')
    a(f'<text x="690" y="420" font-size="12" font-weight="700" fill="#1d1d1f">{E(d["trT"])}</text>')
    a(f'<text x="690" y="440" font-size="10.5" fill="#3a3a3c">{E(d["t1"])}</text>')
    a(f'<rect x="686" y="447" width="258" height="17" rx="3" fill="#dbeaff"/>')
    a(f'<text x="690" y="459" font-size="10.5" fill="#1d1d1f">{E(d["t2"])}</text>')

    a('</g>')
    a(f'<text x="{W/2}" y="530" text-anchor="middle" font-size="14" fill="#3a3a3c">{E(d["foot"])}</text>')
    a('</svg>')
    return "\n".join(o)

out = Path(sys.argv[1])
(out / "architecture.svg").write_text(svg(L["en"]), encoding="utf-8")
(out / "architecture.ja.svg").write_text(svg(L["ja"]), encoding="utf-8")
print("ok")
