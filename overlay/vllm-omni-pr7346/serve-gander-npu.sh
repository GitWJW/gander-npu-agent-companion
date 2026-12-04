#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
export PYTHONPATH="$PWD:$PWD/../vllm-031:$PWD/../vllm-ascend-031:$PWD/../../.gander-deps${PYTHONPATH:+:$PYTHONPATH}"
export VLLM_VERSION=0.31.0
export VLLM_USE_V2_MODEL_RUNNER=0
export HF_HUB_OFFLINE=1

exec /usr/local/python3.12.13/bin/python -m vllm_omni.entrypoints.cli.main serve \
  "$PWD/../../gander-model" --omni --trust-remote-code \
  --deploy-config "$PWD/gander-npu.local.yaml" --served-model-name gander --host 127.0.0.1 --port 8091 "$@"
