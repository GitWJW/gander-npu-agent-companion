#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
export PATH=/usr/local/python3.12.13/bin:$PATH
PY=/usr/local/python3.12.13/bin/python
OMNI="$ROOT/code/vllm-omni-pr7346"
if [[ -f "$ROOT/deploy.env" ]]; then source "$ROOT/deploy.env"; fi
mkdir -p "$ROOT/logs" "$ROOT/gander-workspace"
