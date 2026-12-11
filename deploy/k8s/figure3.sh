#!/usr/bin/env bash
# Figure 3 comparison runs on the cluster.
#   deploy/k8s/figure3.sh submit   package the code, (re)create the job
#   deploy/k8s/figure3.sh logs     follow the job's log
#   deploy/k8s/figure3.sh fetch    copy results to output/figure3/ (starts a small reader pod, then deletes it)
set -euo pipefail
cd "$(dirname "$0")/../.."
NS=data-gatherer
case "${1:?submit | logs | fetch}" in
  submit)
    tar czf /tmp/rop_code.tgz --exclude=__pycache__ rop scripts/figure3_embedding_summary.py
    kubectl -n $NS create configmap rop-figure3-code --from-file=rop_code.tgz=/tmp/rop_code.tgz \
      --dry-run=client -o yaml | kubectl -n $NS apply -f -
    kubectl -n $NS delete job rop-figure3 --ignore-not-found
    kubectl -n $NS apply -f deploy/k8s/figure3.yaml
    ;;
  logs)
    kubectl -n $NS logs -f job/rop-figure3
    ;;
  fetch)
    kubectl -n $NS run rop-fetch --image=python:3.12-slim --restart=Never \
      --overrides='{"spec":{"securityContext":{"runAsNonRoot":true,"runAsUser":1000,"runAsGroup":1000},
        "containers":[{"name":"rop-fetch","image":"python:3.12-slim","command":["sleep","3600"],
        "volumeMounts":[{"name":"work","mountPath":"/work"}]}],
        "volumes":[{"name":"work","persistentVolumeClaim":{"claimName":"rop-pvc"}}]}}'
    kubectl -n $NS wait --for=condition=Ready pod/rop-fetch --timeout=300s
    kubectl -n $NS exec rop-fetch -- tar cf - -C /work/results . | tar xf - -C output/figure3
    kubectl -n $NS delete pod rop-fetch
    ls output/figure3
    ;;
esac
