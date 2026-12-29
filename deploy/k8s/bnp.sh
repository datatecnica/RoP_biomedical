#!/usr/bin/env bash
# Split–merge DP mixture runs (issue #2) on NYU HSRN (context hsrn, namespace data-gatherer).
# Uses a long-lived CPU pod on the rop-pvc volume, because the steps are run and inspected one by one.
#
#   deploy/k8s/bnp.sh pod                 create the pod rop-bnp (32 CPU, 120 GiB, SLEEP seconds, default 24 h)
#   deploy/k8s/bnp.sh install             Julia 1.6.7 + DPMMSubClusters.jl 0.1.13 into /work/julia
#   deploy/k8s/bnp.sh push                copy the scripts to /work/bnp/scripts
#   deploy/k8s/bnp.sh run <cmd...>        run a command in the background on the pod, log to /work/bnp/<name>.log
#   deploy/k8s/bnp.sh fit <X.npy> <out> [args]   the Julia fit, e.g. --alpha 1 --iters 300 --seed 0
#   deploy/k8s/bnp.sh delete              delete the pod (the volume keeps everything)
#
#   POD=<name> runs any step on another pod (default rop-bnp); CPU and MEM size it (default 32
#   and 120Gi; the namespace quota is 64 CPU and 200Gi). rop-pvc is ReadWriteOnce, so a second
#   pod only starts on the first one's node: NODE=<node> pins it there (or make one larger pod).
#
# DPMMSubClusters.jl (GPL-2.0) is installed on the volume and run as a separate process; it is not
# part of this repository. Julia is pinned to 1.6, the newest the package allows; NearestNeighbors
# is pinned to 0.4.13 because later releases need Julia 1.7 despite declaring 1.6 support.
set -euo pipefail
cd "$(dirname "$0")/../.."
NS=data-gatherer
K="kubectl --context hsrn -n $NS"
POD=${POD:-rop-bnp}
CPU=${CPU:-32}
MEM=${MEM:-120Gi}
NODE=${NODE:-}
SLEEP=${SLEEP:-86400}
SEL=""; [ -n "$NODE" ] && SEL="\"nodeSelector\":{\"kubernetes.io/hostname\":\"$NODE\"},"
JL='export JULIA_DEPOT_PATH=/work/julia/depot HOME=/work/julia;'
case "${1:?pod | install | push | run | fit | delete}" in
  pod)
    $K run $POD --image=python:3.12-slim --restart=Never \
      --overrides='{"spec":{'"$SEL"'"securityContext":{"runAsNonRoot":true,"runAsUser":1000,"runAsGroup":1000},
        "containers":[{"name":"c","image":"python:3.12-slim","command":["sleep","'"$SLEEP"'"],
        "resources":{"requests":{"cpu":"'"$CPU"'","memory":"'"$MEM"'"},"limits":{"cpu":"'"$CPU"'","memory":"'"$MEM"'"}},
        "volumeMounts":[{"name":"work","mountPath":"/work"}]}],
        "volumes":[{"name":"work","persistentVolumeClaim":{"claimName":"rop-pvc"}}]}}'
    $K wait --for=condition=Ready pod/$POD --timeout=300s
    ;;
  install)
    $K exec $POD -- sh -c "set -e; mkdir -p /work/julia; cd /work/julia
      [ -x julia-1.6.7/bin/julia ] || { python -c 'import urllib.request as u; u.urlretrieve(\"https://julialang-s3.julialang.org/bin/linux/x64/1.6/julia-1.6.7-linux-x86_64.tar.gz\", \"julia.tgz\")'; tar xzf julia.tgz; rm julia.tgz; }
      $JL ./julia-1.6.7/bin/julia -e 'using Pkg; Pkg.add(name=\"NearestNeighbors\", version=\"0.4.13\"); Pkg.pin(\"NearestNeighbors\");
        Pkg.add(name=\"DPMMSubClusters\", version=\"0.1.13\"); Pkg.add(\"NPZ\"); using DPMMSubClusters, NPZ; println(\"ok\")'"
    ;;
  push)
    $K exec $POD -- mkdir -p /work/bnp/scripts /work/bnp/deploy/k8s
    for f in scripts/topic_bnp.py scripts/dpmm_subclusters.jl scripts/bnp_rhat.py deploy/k8s/bnp_long.sh; do $K cp "$f" "$POD:/work/bnp/$f"; done
    ;;
  run)
    shift
    name=$(echo "$*" | tr -c 'A-Za-z0-9' '_' | cut -c1-60)
    $K exec $POD -- sh -c "cd /work/bnp && PYTHONUNBUFFERED=1 setsid nohup $* > /work/bnp/$name.log 2>&1 < /dev/null &"
    echo "log: /work/bnp/$name.log"
    ;;
  fit)
    shift
    X=${1:?X.npy}; OUT=${2:?out dir}; shift 2
    $K exec $POD -- sh -c "$JL cd /work/bnp && nohup /work/julia/julia-1.6.7/bin/julia -p ${WORKERS:-31} \
      scripts/dpmm_subclusters.jl --data $X --out $OUT $* > $OUT.log 2>&1 &"
    echo "log: $OUT.log"
    ;;
  delete)
    $K delete pod $POD --wait=false
    ;;
esac
