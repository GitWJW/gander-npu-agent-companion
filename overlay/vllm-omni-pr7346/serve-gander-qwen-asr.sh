#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
native="$PWD/../gander-web-custom/Omni-Interaction-Agent-web-custom"
export PYTHONPATH="$PWD/../../.gander-qwen-asr-deps:$PWD/../../.gander-asr-deps:$native/minicpm_ft${PYTHONPATH:+:$PYTHONPATH}"
export HF_HUB_OFFLINE=1
exec /usr/local/python3.12.13/bin/python examples/online_serving/gander_brain/qwen_asr_sidecar.py \
  --model "${GANDER_QWEN_ASR_MODEL:-/workspace/models/Qwen3-ASR-0.6B}" "$@"
