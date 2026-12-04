#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
export PYTHONPATH="$PWD:$PWD/../../.gander-asr-deps${PYTHONPATH:+:$PYTHONPATH}"
task_workspace="${GANDER_TASK_WORKSPACE:-$PWD/../../gander-workspace}"
mkdir -p -- "$task_workspace"
mode=(--conversation-only)
if [[ "${GANDER_ENABLE_BRAIN:-0}" == 1 ]]; then
  brain_mode="${GANDER_BRAIN_MODE:-lean}"
  cli="${GANDER_BACKEND_CLI:-codex}"
  mode=(--brain-mode "$brain_mode" --brain-output-mode prompt --sandbox workspace-write --backend-cli "$cli")
  if [[ "$cli" == opencode ]]; then
    opencode_default=opencode
    if [[ -x "$PWD/../../.gander-opencode/bin/opencode" ]]; then opencode_default="$PWD/../../.gander-opencode/bin/opencode"; fi
    mode+=(--opencode-bin "${GANDER_OPENCODE_BIN:-$opencode_default}"
      --opencode-base-url "${GANDER_OPENCODE_BASE_URL:-}" --opencode-model "${GANDER_OPENCODE_MODEL:-}"
      --opencode-context-tokens "${GANDER_OPENCODE_CONTEXT_TOKENS:-32768}" --opencode-output-tokens "${GANDER_OPENCODE_OUTPUT_TOKENS:-4096}"
      --opencode-timeout "${GANDER_OPENCODE_TIMEOUT:-600}" --opencode-write-approval "${GANDER_OPENCODE_WRITE_APPROVAL:-allow}")
    [[ -z "${GANDER_OPENCODE_COORDINATOR_MODEL:-}" ]] || mode+=(--opencode-coordinator-model "$GANDER_OPENCODE_COORDINATOR_MODEL")
  elif [[ "$cli" == codex ]]; then
    [[ -z "${GANDER_BRAIN_MODEL:-}" ]] || mode+=(--brain-model "$GANDER_BRAIN_MODEL")
    [[ -z "${GANDER_COORDINATOR_MODEL:-}" ]] || mode+=(--coordinator-model "$GANDER_COORDINATOR_MODEL")
  fi
fi

exec /usr/local/python3.12.13/bin/python examples/online_serving/gander_brain/server.py \
  "${mode[@]}" --model gander --backend ws://127.0.0.1:8091 \
  --ref-audio "$PWD/../../gander-model/assets/ref_audio.wav" --max-sessions 2 \
  --asr-language zh --asr-silence-ms 1200 \
  --native-source "${GANDER_NATIVE_SOURCE:-$PWD/../Omni-Interaction-Agent}" \
  --workspace "$task_workspace" --allow-workspace-upload --host 127.0.0.1 --port 7862 "$@"
