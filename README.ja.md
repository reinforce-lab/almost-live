# Almost Live

[English](README.md) | **日本語**

**配信中のオンラインイベントを、録画しながら「止める・戻す・ライブに追いつく」で見るための仕組みです。見るのは iPad や別の Mac のブラウザ。ほぼリアルタイムの文字起こしと、AI による短い見どころメモで、どこへ戻ればよいかが分かります。**

![Almost Live の構成図：Mac がイベントを4秒ごとのセグメントに録画し、Tailscale 経由で配信。iPad などで、止める・戻す・ライブへ戻る、文字起こし、見どころメモを使って見る](docs/architecture.ja.svg)

## 何のためのシステムか

オンラインの講演やミートアップ（Google Meet、Zoom、YouTube Live など）を見ているときに、こんなことをしたい人のためのものです。

- 数分席を外して、**戻ったら続きから**見たい。
- スライドを見逃したので **30秒戻したい**。
- 今の話について誰かと話してから、**ライブへ追いつきたい**。
- 席を外している間に**何があったか**（文字起こしと「絶対見る」「面白い」「飛ばしてよい」などのメモ）を見て、そこへすぐ飛びたい。

イベントを流して録画する Mac が1台と、見るためのブラウザがある端末があれば使えます。

## 仕組み

| 部品 | 役割 |
|---|---|
| `zseg`（Swift） | ScreenCaptureKit で Mac のメインディスプレイとシステム音声を録り、AVAssetWriter で **4秒ごとの fMP4 セグメント**（H.264 / AAC）を書き出す。落ちても自動で再起動し、新しい run フォルダに続きを書く。 |
| `zserve`（Python 標準ライブラリのみ） | セグメントフォルダから毎回作る **HLS（EVENT 型）のプレイリスト**と、視聴ページを配る。 |
| 視聴ページ（`tools/web`） | hls.js のプレーヤー。一時停止、±10秒・±60秒、**ライブへ**、「ライブから何秒遅れか」の表示、見どころの印が付いたタイムライン、クリックで飛べる文字起こしと見どころの欄。保険として Safari で `live.m3u8` を直接開くこともできる。表示は日本語と英語。 |
| `ztrans`（Python） | **mlx-whisper** で、Mac の GPU を使って1分ごとに文字起こしする。 |
| `zhl`（Python） | 5分ごとに、新しい文字起こしから **Claude**（Claude Code の CLI 経由）に見どころメモを0〜3件書かせる。使わなくてもよい。 |
| `zpost`（Python） | 録画後に、セグメントをつないで1本の `recording.mp4` にし、`highlights.json` と `transcript.srt` を書き出す。同じイベントを別に録った動画があれば、音声の照合で時刻を合わせることもできる。 |

正本はセグメントファイルだけです。プレイリスト、タイムライン、状態の表示はいつもそこから作り直すので、どのプロセスがいつ再起動しても、何も失われません。

MacBook Air（M4）で2時間半の連続試験をしたときの実測です。画面の出来事が視聴側に見えるまで約 **20秒**、録画の負荷は CPU 約5%・メモリ約50MB、文字起こしの遅れは平均約45秒、熱による失速はありませんでした。

## 必要なもの

- **Apple Silicon の Mac**（イベントを流して録画する役）。M4 の MacBook Air と macOS 27 で試験済みです。ScreenCaptureKit で音声も録れる最近の macOS なら動くはずですが、試していません。
  - 録画中、この Mac にはイベントだけを表示してください。Almost Live は**メインディスプレイ全体とシステム音声すべて**を録ります。
- **画面とシステムオーディオ録音の許可**（システム設定 → プライバシーとセキュリティ）。Almost Live を起動するターミナルのアプリに与えます。初回の起動で macOS が尋ねるので、許可したらターミナルを再起動してください。
- Xcode Command Line Tools（`swiftc`）、`tmux`、`ffmpeg`、`curl`。
- Python 3.10 以上と **`mlx-whisper`**・`numpy`（venv を推奨）。Whisper のモデル（約1.6GB）は最初の利用時にダウンロードされます。
- あると良いもの：**Tailscale**（録画する Mac と見る端末の両方）。ほかの端末から安全に見るためです。無い場合、サーバーは `127.0.0.1` だけで待ち受けます（`AL_BIND` で変更できます）。
- あると良いもの：ログイン済みの **Claude Code の CLI**（`claude`）。見どころメモに使います。
- 試験用：Node.js 22 以上と Google Chrome。
- ディスク：録画1時間あたり約1GB。

## セットアップ

```sh
git clone https://github.com/reinforce-lab/almost-live.git
cd almost-live

# 録画ツール
./almost-live build                     # -> bin/zseg

# 文字起こし（venv の例）
python3 -m venv ~/.venvs/almost-live
~/.venvs/almost-live/bin/pip install mlx-whisper numpy

# 設定
cp config.example.env config.env
#   AL_PYTHON=~/.venvs/almost-live/bin/python   （フルパスで）
#   AL_LANG=ja        （en など。空なら自動判定）
#   AL_EVENT_NAME="〇〇ミートアップ"   AL_HL_LANG=Japanese
```

Homebrew を使う場合：`brew install tmux ffmpeg`。

## 使い方

1. 録画する Mac で、ブラウザでイベントを開き、最大化して前面に置きます。
2. 終わりの時刻（今日の `HH:MM`、`+秒数`、または Unix 時刻）を指定して録画を始めます。

   ```sh
   ./almost-live start ~/almost-live-work/my-event 21:15
   ./almost-live status        # segments が増えていて、last_segment_age_s が 8 未満なら正常
   ```

3. iPad や別の Mac のブラウザで `http://<録画する Mac の Tailscale の名前か IP>:8765/` を開き、最初に一度「音を出す」を押します。
   - 一時停止、巻き戻し、見どころや文字起こしの行をクリックしてそこへ飛ぶ、「ライブへ」（`L` キー）で追いつく、ができます。
   - 「ライブから −m:ss」が、ライブからの遅れです。「フォーカスが外れたら一時停止」も選べます。
   - 保険の経路：Safari で `http://…:8765/live.m3u8` を直接開きます。
4. 録画は終わりの時刻に自動で止まります（`./almost-live stop` でも止められます）。サーバーは動き続けるので、ページはそのまま録画全体を再生できます。`./almost-live kill` ですべて止まります。
5. 書き出し：

   ```sh
   ./almost-live post ~/almost-live-work/my-event
   # -> my-event/export/recording.mp4, highlights.json, transcript.srt
   ./almost-live post ~/almost-live-work/my-event --align ~/Movies/other-recording.mp4
   # -> 見どころと文字起こしの時刻を、別の録画の時刻に合わせる
   ```

作業フォルダの中身：`ts/`（セグメント。正本）、`transcript/`（1分ごとの JSON）、`highlights.jsonl`、`state/`（各プロセスの状態、視聴位置）、`logs/`（30秒ごとの `metrics.csv` を含む）。

## 設定

設定はすべて環境変数（または `config.env`）で行います。一覧は [`config.example.env`](config.example.env) にあります。主なもの：

| 変数 | 既定値 | 意味 |
|---|---|---|
| `AL_PYTHON` | `python3` | mlx-whisper と numpy が入った Python |
| `AL_LANG` | （自動） | Whisper に渡す話し言葉の言語（`ja`、`en` など） |
| `AL_PORT` / `AL_BIND` | `8765` / localhost と Tailscale の IP | 視聴サーバー |
| `AL_HIGHLIGHTS` | `1` | `0` で AI の見どころメモを使わない |
| `AL_EVENT_NAME`、`AL_HL_LANG` | `online event`、`English` | メモに渡すイベント名と、メモの言語 |
| `AL_SEG_SEC`、`AL_FPS`、`AL_VBR` | `4`、`15`、`1800000` | セグメントの長さ、フレームレート、映像のビットレート |

## 試験

```sh
./test/fault-test.sh                          # 約5分：強制終了からの再起動、静止画面と無音、正常停止 -> PASS/FAIL
python3 test/tscheck.py <workdir>/ts --decode --wall   # 任意の録画を検査する
node test/verify_timeshift.mjs http://127.0.0.1:8765/ --pause 120   # ヘッドレス Chrome で視聴ページを自動操作する
```

## 制約と注意

- 録画する Mac は録画専用です。同じ Mac で視聴すると、視聴ページの音と映像まで録画されてしまいます。見るのは別の端末で。
- 文字起こしはライブから1分ほど遅れて出ます。無音の間は何も出ません。固有名詞はよく誤認識します。
- 見どころメモを使うと、文字起こしのテキストが、あなたの Claude Code のログインを通じて Claude に送られます。
- イベントの規約と、ほかの参加者のプライバシーを守ってください。録画してよい場合だけ使ってください。

設計の記録：[docs/DESIGN.md](docs/DESIGN.md)（英語）。

## ライセンス

MIT（[LICENSE](LICENSE)）。`tools/web/hls.min.js` は hls.js（Apache-2.0）です。[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) を参照してください。
