#!/usr/bin/env bash
# Validate the required production worker auth token in the root .env.
# Usage: scripts/check-worker-env.sh [env-file]   (default: .env)
# Prints variable names only, never values.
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

WORKER_TOKEN="$(env_value WORKER_AUTH_TOKEN)"
if [ -z "$WORKER_TOKEN" ]; then
  echo "WORKER_AUTH_TOKEN is required in ${ENV_FILE} and must be non-empty." >&2
  echo "Generate a dedicated token (for example: openssl rand -hex 24) and set WORKER_AUTH_TOKEN in ${ENV_FILE}." >&2
  exit 1
fi

PWA_TOKEN="$(env_value PWA_AUTH_TOKEN)"
if [ -n "$PWA_TOKEN" ] && [ "$WORKER_TOKEN" = "$PWA_TOKEN" ]; then
  echo "WORKER_AUTH_TOKEN must be distinct from PWA_AUTH_TOKEN in ${ENV_FILE}." >&2
  exit 1
fi

exit 0
