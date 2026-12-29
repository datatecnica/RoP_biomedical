#!/bin/sh
# Issue #7: do the DP-mixture chains converge if they run long? Runs on the rop-bnp pod, unattended:
#
#   A  4 chains at prior scale 0.3 from scratch (seeds 11-14)
#   B  4 chains at prior scale 0.1 started from the end partitions of i3000_ps0.1_s2 (the best
#      log posterior; seeds 21, 22) and i3000_ps0.1_s5 (the worst; seeds 23, 24)
#
# then R-hat and partition ARI (scripts/bnp_rhat.py), assign and stability per step, into
# $D/long. Every chain saves its partition every 500 iterations; rerun this script after a pod
# restart and each chain resumes from its last snapshot, finished chains are skipped.
#
#   deploy/k8s/bnp.sh run sh deploy/k8s/bnp_long.sh       (ITERS=30000 by default)
D=/work/bnp/v2026.12; L=${L:-$D/long}; P=/work/venv/bin/python
ITERS=${ITERS:-30000}; EVERY=${EVERY:-500}
cd /work/bnp; mkdir -p $L
export JULIA_DEPOT_PATH=/work/julia/depot HOME=/work/julia

fit() {  # name prior_scale seed [start partition]
  out=$L/$1
  grep -qs "\"iters\": $ITERS," $out/run.json && return 0
  extra=""
  if [ -n "$(ls $out/snap 2>/dev/null)" ]; then extra="--resume"
  elif [ -n "$4" ]; then extra="--init-labels $4"; fi
  /work/julia/julia-1.6.7/bin/julia -p 7 scripts/dpmm_subclusters.jl --data $D/fit_umap10d.npy \
    --out $out --alpha 1 --prior-scale $2 --iters $ITERS --seed $3 --burnout 20 \
    --snapshot-every $EVERY $extra >> $out.log 2>&1 || echo "FAILED $1 $(date -u)"
}

check() {  # file groups...
  f=$1; shift
  $P scripts/bnp_rhat.py $L "$@" > $f.tmp 2>&1 && mv $f.tmp $f
}

A="ps0.3_s11 ps0.3_s12 ps0.3_s13 ps0.3_s14"
B="ps0.1_s21 ps0.1_s22 ps0.1_s23 ps0.1_s24"
GA="0.3=$(echo $A | tr ' ' ,)"
GB="0.1=$(echo $B | tr ' ' ,) 0.1_from_s2=ps0.1_s21,ps0.1_s22 0.1_from_s5=ps0.1_s23,ps0.1_s24"

# Progress every 6 h into progress_*.txt, for a look before the end.
( while [ ! -f $L/ALL_DONE ]; do sleep 21600
    check $L/progress_A.txt $GA; [ -d $L/ps0.1_s21 ] && check $L/progress_B.txt $GB; done ) &

echo "A start $(date -u)"
pids=""; for s in 11 12 13 14; do fit ps0.3_s$s 0.3 $s & pids="$pids $!"; done
wait $pids  # not a bare wait: the progress loop is a child too
echo "A done $(date -u)"
check $L/rhat_A.txt $GA

echo "B start $(date -u)"
pids=""
for s in 21 22; do fit ps0.1_s$s 0.1 $s $D/i3000_ps0.1_s2/labels.npy & pids="$pids $!"; done
for s in 23 24; do fit ps0.1_s$s 0.1 $s $D/i3000_ps0.1_s5/labels.npy & pids="$pids $!"; done
wait $pids
echo "B done $(date -u)"
check $L/rhat_B.txt $GB

for r in $A $B; do
  [ -f $L/$r/assign.json ] || $P scripts/topic_bnp.py assign --sel $D --fit $L/$r || echo "FAILED assign $r"
done
set -- $A; $P scripts/topic_bnp.py stability --sel $D --out $L/stability_A.csv \
  s11=$L/$1 s12=$L/$2 s13=$L/$3 s14=$L/$4
set -- $B; $P scripts/topic_bnp.py stability --sel $D --out $L/stability_B.csv \
  s21=$L/$1 s22=$L/$2 s23=$L/$3 s24=$L/$4
touch $L/ALL_DONE
echo "ALL DONE $(date -u)"
