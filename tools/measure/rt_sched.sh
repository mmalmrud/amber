#!/bin/bash
# usage: rt.sh LABEL SECONDS LOADERS  : counts main underruns + schedstat deltas of the main camilladsp threads
L=$1; D=$2; N=$3; cd /tmp/ib
PID=$(pgrep -x camilladsp | while read p; do ss -ltnp | grep -q "127.0.0.1:1234.*pid=$p," && echo $p; done)
snap(){ for t in /proc/$PID/task/*; do cat $t/schedstat; done | awk '{r+=$1;w+=$2;n+=$3} END{print r,w,n}'; }
S0=$(date +"%F %T"); a=($(snap))
pids=""; for i in $(seq 1 $N); do (while :; do :; done) & pids="$pids $!"; done
sleep $D
b=($(snap)); [ -n "$pids" ] && kill $pids 2>/dev/null; S1=$(date +"%F %T")
u=$(journalctl -u camilladsp --since "$S0" --until "$S1" --no-pager | grep -c underrun)
bu=$(journalctl -u "amber-bridge@*" --since "$S0" --until "$S1" --no-pager | grep -c underrun)
echo "$L: $S0 .. $S1 loaders=$N sched=$(chrt -p $PID | head -1 | awk '{print $NF}') main_underruns=$u bridge_underruns=$bu run_ms=$(( (${b[0]}-${a[0]})/1000000 )) wait_ms=$(( (${b[1]}-${a[1]})/1000000 )) slices=$(( ${b[2]}-${a[2]} )) avg_wait_us=$(( (${b[1]}-${a[1]})/1000/(${b[2]}-${a[2]}+1) ))"
