#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
cpu='bonsai2-prism-guarded-arm64:v7.2.8-native-npu'
npu='bonsai-minilm-synap-arm64:v4.1-swap-aware'
fallback='bonsai-minilm-cpu-arm64:v1.0-int8'
manifest=images/build-order.txt
die() { echo "ERROR: $*" >&2; exit 1; }
[[ -s "$manifest" ]] || die "Restore original build contexts and create $manifest (see README)."
declare -a tags=() contexts=()
declare -A seen=()
while read -r tag context extra || [[ -n "${tag:-}" ]]; do
  [[ -z "${tag:-}" || "$tag" == \#* ]] && continue
  [[ -n "${context:-}" && -z "${extra:-}" && "$context" == images/* && "$context" != *..* ]] || die "Invalid build-order line: $tag"
  [[ -f "$context/Dockerfile" ]] || die "Missing original Dockerfile: $context/Dockerfile"
  [[ -z "${seen[$tag]:-}" ]] || die "Duplicate tag: $tag"
  tags+=("$tag"); contexts+=("$context"); seen[$tag]=1
done < "$manifest"
[[ -n "${seen[$cpu]:-}" && -n "${seen[$npu]:-}" && -n "${seen[$fallback]:-}" ]] || die "Manifest must include all final image contexts."
for i in "${!tags[@]}"; do
  docker build --platform linux/arm64 --tag "${tags[$i]}" "${contexts[$i]}"
done
for tag in "$cpu" "$npu" "$fallback"; do
  [[ "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$tag")" == linux/arm64 ]] || die "Incorrect image platform: $tag"
done
# Check shipped hashes, source syntax and native dependencies without inference.
# Run real_smoke.py manually on the board when hardware verification is wanted.
docker run --rm --network none --read-only --cap-drop ALL --memory=224m --memory-swap=224m \
  --tmpfs /tmp:rw,size=8m,mode=1777 --entrypoint python \
  "$fallback" /app/verify_artifacts.py /app /opt/minilm
mkdir -p dist
docker save "$cpu" | gzip -1 > dist/bonsai4b-arm64.tar.gz
docker save "$npu" | gzip -1 > dist/minilm-synap-arm64.tar.gz
docker save "$fallback" | gzip -1 > dist/minilm-cpu-arm64.tar.gz
cp compose.yaml README.md dist/
(cd dist && sha256sum bonsai4b-arm64.tar.gz minilm-synap-arm64.tar.gz minilm-cpu-arm64.tar.gz compose.yaml README.md > SHA256SUMS)
