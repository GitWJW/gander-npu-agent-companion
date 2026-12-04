#!/usr/bin/env bash
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
cd "$OMNI"
exec ./serve-gander-npu.sh "$@"
