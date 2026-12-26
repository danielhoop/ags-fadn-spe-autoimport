#!/usr/bin/env bash
set -e
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
if [[ $# -gt 0 ]]; then
    export SPE_HTTP_PORT="$1"
fi
exec ./.venv-wsl/bin/python -m spe_autoimport.http
