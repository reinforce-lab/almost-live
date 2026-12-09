#!/bin/zsh
# metrics.sh <workdir> <until-epoch> : every 30 s append one CSV row to <workdir>/logs/metrics.csv (soak-test evidence)
W=$1; U=$2; F=$W/logs/metrics.csv; mkdir -p $W/logs
pc() {  # sum %cpu and RSS(MB) over matching processes, skipping shells/tee (restart loops)
  local cpu=0 mb=0 n=0 p c comm
  for p in $(pgrep -f "$1"); do
    comm=$(ps -o comm= -p $p 2>/dev/null); [[ -z $comm || $comm == *zsh || $comm == *bash || $comm == tee || $comm == */tee ]] && continue
    c=($(ps -o %cpu=,rss= -p $p)); cpu=$(( cpu + c[1] )); mb=$(( mb + c[2] / 1024 )); n=$(( n + 1 ))
  done
  (( n > 0 )) && printf "%.1f,%d" $cpu $mb || echo ","
}
[[ -s $F ]] || echo "time,zseg_cpu,zseg_mb,zserve_cpu,zserve_mb,ztrans_cpu,ztrans_mb,replayd_cpu,replayd_mb,windowserver_cpu,windowserver_mb,load1,mem_free_pct,therm,disk_free_gb,work_mb,segments,last_seg_age_s,live_t,transcript_lag_s,highlights,runs" > $F
while (( $(date +%s) < U )); do
  st=$(curl -s -m 3 http://127.0.0.1:${AL_PORT:-8765}/state.json | python3 -c 'import json,sys
try:
  s=json.load(sys.stdin); print(",".join(str(s.get(k,"")) for k in ("segments","last_segment_age_s","live_t","transcript_lag_s","highlights","runs")))
except Exception: print(",,,,,")')
  therm=$(pmset -g therm 2>/dev/null | grep -Eo "CPU_Speed_Limit[^0-9]*[0-9]+" | grep -Eo "[0-9]+$"); therm=${therm:-nowarn}
  mf=$(memory_pressure 2>/dev/null | grep -Eo "free percentage: [0-9]+" | grep -Eo "[0-9]+$")
  echo "$(date +%T),$(pc "${ZSEG_BIN:-bin/zseg} "),$(pc 'zserve.py'),$(pc 'ztrans.py'),$(pc '/usr/libexec/replayd'),$(pc 'WindowServer'),$(sysctl -n vm.loadavg | awk '{print $2}'),$mf,$therm,$(df -g $W | awk 'NR==2{print $4}'),$(du -sm $W | cut -f1),$st" >> $F
  sleep 30
done
