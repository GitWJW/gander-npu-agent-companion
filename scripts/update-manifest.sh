#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
# Only the pinned deployment inputs are checksummed; docs and runtime outputs are excluded.
{ printf '%s\0' ./bootstrap.sh ./install-deps.sh ./sources.tsv ./deploy.env.example
  find ./patches ./overlay ./requirements ./scripts -type f -print0
} | sort -z | xargs -0 sha256sum > SHA256SUMS
sha256sum --quiet -c SHA256SUMS
