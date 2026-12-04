#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
py=/usr/local/python3.12.13/bin/python
[[ -x "$py" ]] || { echo "Expected Python 3.12.13 at $py; see README." >&2; exit 1; }
"$py" -m pip install --no-deps --target "$PWD/.gander-deps" -r requirements/codec.txt
"$py" -m pip install --no-deps --target "$PWD/.gander-asr-deps" -r requirements/asr.txt
"$py" -m pip install --no-deps --target "$PWD/.gander-qwen-asr-deps" -r requirements/qwen-asr.txt
mkdir -p .gander-opencode/bin
if [[ ! -x .gander-opencode/bin/opencode ]]; then
  curl -fL --retry 3 https://github.com/anomalyco/opencode/releases/download/v1.2.27/opencode-linux-arm64.tar.gz -o .gander-opencode/opencode-linux-arm64-1.2.27.tar.gz
  printf '%s  %s\n' bcd91a3ebe9480ffb1702e5c71168d451150421acc99c6d1abf5edc5e2cb39f5 .gander-opencode/opencode-linux-arm64-1.2.27.tar.gz | sha256sum -c -
  tar -xzf .gander-opencode/opencode-linux-arm64-1.2.27.tar.gz -C .gander-opencode/bin
fi
[[ "$(.gander-opencode/bin/opencode --version)" == 1.2.27 ]]
