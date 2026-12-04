#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
exec ./serve-gander-qwen-asr.sh --device npu --device-index "${GANDER_ASR_NPU_INDEX:-1}" "$@"
