#!/bin/zsh
# fault-test.sh [outdir] : ~5 minute self-test of the capture tool (no server needed).
#   0-90 s   normal recording           -> play any video with sound on this Mac
#   90 s     kill -9 zseg               -> the wrapper must restart it into a new runNN/ within a few seconds
#   150-220 s (manual, optional) pause the video: static screen + silence must still produce segments
#   280 s    SIGINT                     -> clean stop with ENDED
# Then runs test/tscheck.py --decode --wall and prints PASS/FAIL.
ROOT=${0:A:h:h}; T=$ROOT/tools
W=${1:-$(mktemp -d -t almost-live-fault)}; mkdir -p $W
BIN=${ZSEG_BIN:-$ROOT/bin/zseg}; export ZSEG_BIN=$BIN
[[ -x $BIN ]] || { echo "build first: $ROOT/almost-live build"; exit 1; }
U=$(( $(date +%s) + 600 ))
echo "workdir: $W  (play a video with sound now)"
$T/zseg-run.sh $W/ts $U > $W/zseg.log 2>&1 &
sleep 90;  echo "$(date +%T) kill -9 zseg";                pkill -9 -f "^$BIN $W/ts"
sleep 60;  echo "$(date +%T) (optional) pause your video for ~70 s now"
sleep 130; echo "$(date +%T) SIGINT";                      pkill -INT -f "^$BIN $W/ts"
for i in {1..30}; do [[ -e $W/ts/ENDED ]] && break; sleep 1; done
wait
echo "$(date +%T) ENDED: $(cat $W/ts/ENDED 2>/dev/null)"
grep -E "zseg-run|FATAL|stopping|ENDED" $W/zseg.log
python3 $ROOT/test/tscheck.py $W/ts --decode --wall
