#!/usr/bin/env bash
# Stand-independent build context with a pinned upstream tree and no credentials.
set -euo pipefail
umask 077
here=$(cd "$(dirname "$0")" && pwd)
stand="${1:-$HOME/.local/share/sre-research/stand}"
test "$(git -C "$stand/sregym" rev-parse HEAD)" = 5ed86a8fdfa98637dbd3c8bac6a9a6228ed5d5c0
context=$(mktemp -d)
trap 'rm -rf -- "$context"' EXIT
git -C "$stand/sregym" archive HEAD clients/mini_sre clients/harness clients/codex | tar -C "$context" -xf -
install -d "$context/clients/yandex_sre"
install -m 644 "$here"/clients/yandex_sre/{__init__,backend,cluster_worker,driver}.py "$context/clients/yandex_sre/"
install -m 755 "$stand/tools/bin/kubectl" "$context/kubectl"
cp "$here/Dockerfile.candidate" "$context/Dockerfile"
docker build --network=none --pull=false -q -t sre-research-agent:r1 "$context"
docker run --rm --network=none --entrypoint kubectl sre-research-agent:r1 version --client=true
