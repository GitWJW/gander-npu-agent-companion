#!/usr/bin/env bash
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
model=${GANDER_RELEASE_MODEL:-/workspace/models/Gander}
[[ -f "$model/release_manifest.json" ]]
[[ ! -e "$ROOT/gander-model" ]] || { echo "gander-model already exists; not overwriting"; exit 1; }
cd "$OMNI"
export PYTHONPATH="$OMNI:$ROOT/code/vllm-031:$ROOT/code/vllm-ascend-031:$ROOT/.gander-deps${PYTHONPATH:+:$PYTHONPATH}"
"$PY" -m vllm_omni.model_executor.models.minicpmo_4_5.gander "$model" "$ROOT/gander-model"
