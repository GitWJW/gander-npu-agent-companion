#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
export PYTHONPATH="$PWD:$PWD/../vllm-031:$PWD/../vllm-ascend-031:$PWD/../../.gander-deps${PYTHONPATH:+:$PYTHONPATH}"

exec /usr/local/python3.12.13/bin/python - "${1:-/tmp/gander-npu-duplex}" <<'PY'
from pathlib import Path
import sys
from types import SimpleNamespace

from tests.helpers.runtime import send_duplex_concurrent_audio_request

send_duplex_concurrent_audio_request(
    server=SimpleNamespace(host="127.0.0.1", port=8091, model="gander"),
    input_wav=Path("tests/assets/minicpmo_4_5/response_required_16k.wav"),
    ref_audio=Path("../../gander-model/assets/ref_audio.wav").resolve(),
    output_dir=Path(sys.argv[1]),
    sessions=2,
)
print("Passed two concurrent sessions, two completed audio turns each, and admission/isolation checks.")
PY
