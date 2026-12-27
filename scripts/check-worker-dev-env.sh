#!/usr/bin/env bash
# Validate the required development worker auth token in the root .env.
# Usage: scripts/check-worker-dev-env.sh [env-file]   (default: .env)
# Prints variable names only, never values. The dev token must be non-empty
# and distinct from both production tokens; dev never falls back to them.
set -euo pipefail

ENV_FILE="${1:-.env}"

env_value() {
  # env_value KEY — last active KEY= line from ENV_FILE, trimmed of CR/edges.
  local key="$1" raw
  [ -f "$ENV_FILE" ] || return 0
  raw=$(grep -E "^${key}=" "$ENV_FILE" | tail -1 | cut -d= -f2- || true)
  raw="${raw%$'\r'}"
  # Trim leading/trailing whitespace.
  raw="${raw#"${raw%%[![:space:]]*}"}"
  raw="${raw%"${raw##*[![:space:]]}"}"
  printf '%s' "$raw"
}

DEV_TOKEN="$(env_value WORKER_DEV_AUTH_TOKEN)"
if [ -z "$DEV_TOKEN" ]; then
  echo "WORKER_DEV_AUTH_TOKEN is required in ${ENV_FILE} and must be non-empty." >&2
  echo "Generate a dedicated development token (for example: openssl rand -hex 24) and set WORKER_DEV_AUTH_TOKEN in ${ENV_FILE}." >&2
  echo "Development never reuses WORKER_AUTH_TOKEN or PWA_AUTH_TOKEN." >&2
  exit 1
fi

PWA_TOKEN="$(env_value PWA_AUTH_TOKEN)"
if [ -n "$PWA_TOKEN" ] && [ "$DEV_TOKEN" = "$PWA_TOKEN" ]; then
  echo "WORKER_DEV_AUTH_TOKEN must be distinct from PWA_AUTH_TOKEN in ${ENV_FILE}." >&2
  exit 1
fi

PROD_WORKER_TOKEN="$(env_value WORKER_AUTH_TOKEN)"
if [ -n "$PROD_WORKER_TOKEN" ] && [ "$DEV_TOKEN" = "$PROD_WORKER_TOKEN" ]; then
  echo "WORKER_DEV_AUTH_TOKEN must be distinct from WORKER_AUTH_TOKEN in ${ENV_FILE}." >&2
  exit 1
fi

exit 0
