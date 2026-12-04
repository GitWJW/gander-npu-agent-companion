#!/usr/bin/env bash
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
export GANDER_QWEN_ASR_MODEL=${GANDER_QWEN_ASR_MODEL:-/workspace/models/Qwen3-ASR-1.7B}
cd "$OMNI"
exec ./serve-gander-qwen-asr-npu.sh "$@"
