#!/usr/bin/env bash
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
export GANDER_ENABLE_BRAIN=${GANDER_ENABLE_BRAIN:-1}
export GANDER_BACKEND_CLI=${GANDER_BACKEND_CLI:-opencode}
export GANDER_BRAIN_MODE=${GANDER_BRAIN_MODE:-lean}
cd "$OMNI"
exec ./serve-gander-web.sh --port "${GANDER_WEB_PORT:-7863}" --asr-url http://127.0.0.1:8995 "$@"
