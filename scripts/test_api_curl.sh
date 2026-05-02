#!/usr/bin/env sh
# Exercise the slicer HTTP API with curl.
#
# Prerequisites: service reachable (e.g. `docker compose up` with host port 8888).
#
# Usage:
#   ./scripts/test_api_curl.sh                    # default: files/inputs/HGX-Lite-2.stl
#   DEFAULT_STL=/other/path.stl ./scripts/test_api_curl.sh   # override default
#   ./scripts/test_api_curl.sh /path/to/model.stl
#   BASE_URL=http://127.0.0.1:8888 ./scripts/test_api_curl.sh ./my.stl
#
# Optional:
#   POLL_SECS=5 MAX_WAIT_SECS=600 — status polling (defaults: 5 / 600)

set -eu

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"


BASE_URL="${BASE_URL:-http://127.0.0.1:8888}"
POLL_SECS="${POLL_SECS:-5}"
MAX_WAIT_SECS="${MAX_WAIT_SECS:-600}"
DEFAULT_STL="${DEFAULT_STL:-$ROOT/files/inputs/HGX-Lite-2.stl}"

STL=""
if [ "$#" -ge 1 ]; then
  if [ ! -f "$1" ]; then
    echo "Not a file: $1" >&2
    exit 2
  fi
  STL="$1"
else
  STL="$DEFAULT_STL"
fi

if [ -z "$STL" ] || [ ! -f "$STL" ]; then
  echo "Usage: $0 [/path/to/model.stl]" >&2
  echo "  With no argument, uses files/inputs/HGX-Lite-2.stl (or DEFAULT_STL)." >&2
  echo "Example: $0 \"\$HOME/models/cube.stl\"" >&2
  echo "Env: BASE_URL (default $BASE_URL), DEFAULT_STL, POLL_SECS, MAX_WAIT_SECS" >&2
  exit 2
fi

if [ "$#" -lt 1 ]; then
  echo "Using STL (default): $STL" >&2
fi

echo "==> Health: GET $BASE_URL/docs (expect 200)"
curl -fsS -o /dev/null -w "HTTP %{http_code}\n" "$BASE_URL/docs" || {
  echo "Is the API up? Try: docker compose up --build" >&2
  exit 1
}

echo "==> POST $BASE_URL/v1/slice (upload STL)"
RESP="$(mktemp)"
trap 'rm -f "$RESP"' EXIT INT TERM

curl -fsS -X POST "$BASE_URL/v1/slice" \
  -H "Accept: application/json" \
  -F "file=@${STL};type=application/octet-stream" \
  -o "$RESP" -w "\nHTTP %{http_code}\n"

JOB_ID="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['job_id'])" "$RESP")"
OUT_PATH="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['output_path'])" "$RESP")"

echo "job_id=$JOB_ID"
echo "output_path=$OUT_PATH"

echo "==> Poll GET $BASE_URL/v1/status/$JOB_ID until completed or failed"
deadline=$(( $(date +%s) + MAX_WAIT_SECS ))
while :; do
  STATUS_BODY="$(mktemp)"
  curl -fsS "$BASE_URL/v1/status/$JOB_ID" -o "$STATUS_BODY" -w "HTTP %{http_code}\n"
  ST="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['status'])" "$STATUS_BODY")"
  echo "status=$ST"
  if [ "$ST" = "completed" ]; then
    echo "metadata:"
    python3 -c "import json,sys; print(json.dumps(json.load(open(sys.argv[1]))['metadata'], indent=2))" "$STATUS_BODY"
    rm -f "$STATUS_BODY"
    break
  fi
  if [ "$ST" = "failed" ]; then
    python3 -c "import json,sys; d=json.load(open(sys.argv[1])); print('error:', d.get('error'))" "$STATUS_BODY"
    rm -f "$STATUS_BODY"
    exit 1
  fi
  rm -f "$STATUS_BODY"
  now=$(date +%s)
  if [ "$now" -ge "$deadline" ]; then
    echo "Timed out after ${MAX_WAIT_SECS}s" >&2
    exit 1
  fi
  sleep "$POLL_SECS"
done

PREVIEW_OUT="${TMPDIR:-/tmp}/slicer-preview-${JOB_ID}.png"
echo "==> GET $BASE_URL/v1/preview/$JOB_ID -> $PREVIEW_OUT"
curl -fsS "$BASE_URL/v1/preview/$JOB_ID" -o "$PREVIEW_OUT" -w "HTTP %{http_code}\n"
echo "Saved preview: $PREVIEW_OUT"

echo "==> GET $BASE_URL/api/slicer/preview/$JOB_ID (UI alias, expect same 200)"
curl -fsS "$BASE_URL/api/slicer/preview/$JOB_ID" -o /dev/null -w "HTTP %{http_code}\n"

ZIP_OUT="${TMPDIR:-/tmp}/slicer-job-${JOB_ID}.zip"
echo "==> GET $BASE_URL/v1/download/$JOB_ID -> $ZIP_OUT"
curl -fsS "$BASE_URL/v1/download/$JOB_ID" -o "$ZIP_OUT" -w "HTTP %{http_code}\n"
echo "Saved zip: $ZIP_OUT"

echo "==> GET $BASE_URL/api/slicer/download/$JOB_ID (UI alias, expect 200)"
curl -fsS "$BASE_URL/api/slicer/download/$JOB_ID" -o /dev/null -w "HTTP %{http_code}\n"

echo "Done."

docker logs online_slicer-slicer-service-1
