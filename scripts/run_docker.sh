#!/usr/bin/env sh
# Auto-build and run: rebuilds the slicer image, then runs the batch job in a one-off
# container (--rm). Uses docker compose run --build so each invocation builds first,
# then executes the image CMD (or your command if you pass arguments).
#
# POSIX sh (no pipefail): safe with `sh scripts/run_docker.sh` and `./scripts/run_docker.sh`.
#
# Usage:
#   ./scripts/run_docker.sh
#   ./scripts/run_docker.sh python3 /app/batch_slice.py -c /app/config.docker.yaml --dry-run
set -eu

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

# exec docker compose run --rm --build slicer-service "$@"
docker compose up -d --build
