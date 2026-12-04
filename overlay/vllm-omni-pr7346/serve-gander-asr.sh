#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
native="$PWD/../gander-web-custom/Omni-Interaction-Agent-web-custom"
export PYTHONPATH="$native/minicpm_ft:$PWD/../../.gander-asr-deps${PYTHONPATH:+:$PYTHONPATH}"
export HF_HUB_OFFLINE=1
exec /usr/local/python3.12.13/bin/python -m mcpmft.infer.asr \
  --model "${GANDER_WHISPER_MODEL:-/workspace/models/faster-whisper-large-v3}" --device cpu --compute-type int8 \
  --beam-size 4 --vad-threshold 0.45 --min-active-speech-ms 160 \
  --cpu-threads 8 --workers 2 --host 127.0.0.1 --port 8995 "$@"
