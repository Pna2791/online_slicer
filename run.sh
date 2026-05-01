#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [[ -d .venv ]]; then
  # shellcheck source=/dev/null
  source .venv/bin/activate
fi

CONFIG="${CONFIG:-config.yaml}"
exec python3 batch_slice.py --config "$CONFIG" "$@"
