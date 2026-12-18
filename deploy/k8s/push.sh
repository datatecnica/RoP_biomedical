#!/usr/bin/env bash
# Copy a local file into a pod in 20 MB chunks and verify its SHA-256.
# kubectl exec/cp transfers over ~30 MB drop on HSRN, so large files go in pieces.
#   deploy/k8s/push.sh LOCAL_FILE POD:/remote/path
set -euo pipefail
src=$1; pod=${2%%:*}; dst=${2#*:}
K="kubectl --context hsrn -n data-gatherer"
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
split -b 20m "$src" "$tmp/part."
$K exec "$pod" -- mkdir -p "$(dirname "$dst")" "$dst.parts"
n=0; for p in "$tmp"/part.*; do $K cp "$p" "$pod:$dst.parts/$(basename "$p")" >/dev/null; n=$((n+1)); done
$K exec "$pod" -- sh -c "cat '$dst.parts'/part.* > '$dst' && rm -rf '$dst.parts'"
want=$(shasum -a 256 "$src" | cut -d' ' -f1)
got=$($K exec "$pod" -- sha256sum "$dst" | cut -d' ' -f1)
[ "$want" = "$got" ] || { echo "checksum mismatch for $dst" >&2; exit 1; }
echo "pushed $src -> $pod:$dst ($n chunks, sha256 $want)"
