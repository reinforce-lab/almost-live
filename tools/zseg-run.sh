#!/bin/zsh
# zseg-run.sh <tsdir> <until-epoch> : run zseg, restart on abnormal exit (max 3 restarts per 10 min).
# Each restart goes into a new runNN dir (zseg does that); stops when ENDED exists or until has passed.
TS=$1; UNTIL=$2; BIN=${ZSEG_BIN:-${0:A:h}/../bin/zseg}
mkdir -p $TS; typeset -a starts
while true; do
  now=$(date +%s)
  [[ -e $TS/ENDED ]] && { echo "[zseg-run] ENDED present, done"; exit 0; }
  (( now >= UNTIL )) && { echo "[zseg-run] until reached"; date +"%s until-reached-by-wrapper" > $TS/ENDED; exit 0; }
  recent=0
  for s in $starts; do (( s > now - 600 )) && (( recent++ )); done
  if (( recent >= 4 )); then echo "[zseg-run] $recent starts within 10 min -> giving up (L4)"; date +"%s gave-up" > $TS/GAVE_UP; exit 1; fi
  starts+=($now)
  echo "[zseg-run] $(date +%T) starting zseg (recent starts: $((recent)))"
  $BIN $TS --until $UNTIL ${=ZSEG_OPTS}
  rc=$?
  echo "[zseg-run] $(date +%T) zseg exited rc=$rc"
  [[ -e $TS/ENDED ]] && exit 0
  sleep 2
done
