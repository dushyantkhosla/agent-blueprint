#!/usr/bin/env bash
# Validate the required development worker auth token in the root .env.
# Usage: scripts/check-worker-dev-env.sh [env-file]   (default: .env)
# Prints variable names only, never values. The dev token must be non-empty
# and distinct from both production tokens; dev never falls back to them.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/worker-env-lib.sh
source "$SCRIPT_DIR/worker-env-lib.sh"

ENV_FILE="${1:-.env}"

if ! DEV_TOKEN="$(env_value WORKER_DEV_AUTH_TOKEN "$ENV_FILE")"; then
  exit 1
fi
if [[ "$DEV_TOKEN" =~ ^[[:space:]]*$ ]]; then
  echo "WORKER_DEV_AUTH_TOKEN is required in ${ENV_FILE} and must be non-empty." >&2
  echo "Generate a dedicated development token (for example: openssl rand -hex 24) and set WORKER_DEV_AUTH_TOKEN in ${ENV_FILE}." >&2
  echo "Development never reuses WORKER_AUTH_TOKEN or PWA_AUTH_TOKEN." >&2
  exit 1
fi

if ! env_value_is_empty PWA_AUTH_TOKEN "$ENV_FILE"; then
  status=0
  env_values_equal WORKER_DEV_AUTH_TOKEN PWA_AUTH_TOKEN "$ENV_FILE" || status=$?
  if [ "$status" -eq 0 ]; then
    echo "WORKER_DEV_AUTH_TOKEN must be distinct from PWA_AUTH_TOKEN in ${ENV_FILE}." >&2
    exit 1
  fi
  if [ "$status" -ne 1 ]; then
    exit 1
  fi
fi

if ! env_value_is_empty WORKER_AUTH_TOKEN "$ENV_FILE"; then
  status=0
  env_values_equal WORKER_DEV_AUTH_TOKEN WORKER_AUTH_TOKEN "$ENV_FILE" || status=$?
  if [ "$status" -eq 0 ]; then
    echo "WORKER_DEV_AUTH_TOKEN must be distinct from WORKER_AUTH_TOKEN in ${ENV_FILE}." >&2
    exit 1
  fi
  if [ "$status" -ne 1 ]; then
    exit 1
  fi
fi

exit 0
