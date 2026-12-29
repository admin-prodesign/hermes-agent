#!/usr/bin/env bash
# Live verify for a scoped portal api_server. Does not start a model turn unless
# PORTAL_VERIFY_REAL_TURN=1. The key is read from the environment or an env file
# and is never printed. Exits nonzero on the first mismatch. Cleans up only what
# this run created.
set -u

BASE_URL="${BASE_URL:-http://127.0.0.1:8642/p/pdone}"
BASE_URL="${BASE_URL%/}"
EMP_A="${EMP_A:?set EMP_A to an active employee id}"
EMP_B="${EMP_B:?set EMP_B to a different active employee id}"
SID="portal-verify-a-$(date +%s)-$$"
CREATED=0
ROOT_URL="${BASE_URL%/p/*}"

read_key_from_file() {
  awk -F= '/^API_SERVER_KEY=/{sub(/^[^=]*=/,""); gsub(/^"|"$/,""); print; exit}' "$1"
}

if [ -n "${API_SERVER_KEY:-}" ]; then
  KEY="$API_SERVER_KEY"
elif [ -n "${PDONE_ENV:-}" ]; then
  KEY="$(read_key_from_file "$PDONE_ENV")"
else
  echo "set API_SERVER_KEY or PDONE_ENV" >&2
  exit 2
fi
if [ -z "$KEY" ]; then
  echo "API server key is empty" >&2
  exit 2
fi

curl_escape() {
  local s=$1
  s=${s//\\/\\\\}
  s=${s//\"/\\\"}
  printf '%s' "$s"
}

curl_code() {
  local method=$1 url=$2 key=$3 emp=${4:-} data=${5:-}
  {
    printf 'silent\nshow-error\n'
    printf 'request = "%s"\n' "$(curl_escape "$method")"
    printf 'url = "%s"\n' "$(curl_escape "$url")"
    if [ -n "$key" ]; then
      printf 'header = "Authorization: Bearer %s"\n' "$(curl_escape "$key")"
    fi
    if [ -n "$emp" ]; then printf 'header = "X-PD-Employee-Id: %s"\n' "$(curl_escape "$emp")"; fi
    if [ -n "$data" ]; then
      printf 'header = "Content-Type: application/json"\n'
      printf 'data = "%s"\n' "$(curl_escape "$data")"
    fi
    printf 'output = "/dev/null"\nwrite-out = "%%{http_code}"\n'
  } | curl -K -
}

expect() {
  local label=$1 want=$2
  shift 2
  local got
  got="$(curl_code "$@")"
  printf '%s: %s\n' "$label" "$got"
  if [ "$got" != "$want" ]; then
    echo "mismatch: $label expected $want got $got" >&2
    exit 1
  fi
}

cleanup() {
  if [ "$CREATED" = 1 ]; then
    curl_code DELETE "$BASE_URL/api/sessions/${SID}" "$KEY" "$EMP_A" >/dev/null || true
  fi
}
trap cleanup EXIT

expect "bare health" 200 GET "$ROOT_URL/health" ""
expect "root API refused" 404 GET "$ROOT_URL/api/sessions" "$KEY"
expect "default prefix refused" 404 GET "$ROOT_URL/p/default/api/sessions" "$KEY"
expect "missing identity" 401 GET "$BASE_URL/api/sessions" "$KEY"
expect "unknown employee" 403 GET "$BASE_URL/api/sessions" "$KEY" emp-nobody
expect "create session" 201 POST "$BASE_URL/api/sessions" "$KEY" "$EMP_A" "{\"id\":\"${SID}\"}"
CREATED=1
expect "cross-employee session" 404 GET "$BASE_URL/api/sessions/${SID}" "$KEY" "$EMP_B"
expect "missing run" 404 GET "$BASE_URL/v1/runs/portal-verify-missing" "$KEY" "$EMP_A"
expect "approval refused" 404 POST "$BASE_URL/v1/runs/portal-verify-missing/approval" "$KEY" "$EMP_A" '{"choice":"once"}'
expect "disallowed route" 404 POST "$BASE_URL/v1/chat/completions" "$KEY" "$EMP_A" '{"messages":[{"role":"user","content":"hi"}]}'

if [ "${PORTAL_VERIFY_REAL_TURN:-}" = 1 ]; then
  expect "opt-in real turn" 202 POST "$BASE_URL/v1/runs" "$KEY" "$EMP_A" "{\"session_id\":\"${SID}\",\"input\":\"portal isolation verify\"}"
fi
