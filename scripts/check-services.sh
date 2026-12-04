#!/usr/bin/env bash
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
curl -fsS http://127.0.0.1:8091/health; echo
curl -fsS http://127.0.0.1:8995/health; echo
curl -fsS "http://127.0.0.1:${GANDER_WEB_PORT:-7863}/brain/config"; echo
curl -fsS "http://127.0.0.1:${GANDER_WEB_PORT:-7863}/" -o /dev/null
