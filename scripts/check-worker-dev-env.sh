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

DEV_TOKEN="$(env_value WORKER_DEV_AUTH_TOKEN "$ENV_FILE")"
if [[ "$DEV_TOKEN" =~ ^[[:space:]]*$ ]]; then
  echo "WORKER_DEV_AUTH_TOKEN is required in ${ENV_FILE} and must be non-empty." >&2
  echo "Generate a dedicated development token (for example: openssl rand -hex 24) and set WORKER_DEV_AUTH_TOKEN in ${ENV_FILE}." >&2
  echo "Development never reuses WORKER_AUTH_TOKEN or PWA_AUTH_TOKEN." >&2
  exit 1
fi

PWA_TOKEN="$(env_value PWA_AUTH_TOKEN "$ENV_FILE")"
if [ -n "$PWA_TOKEN" ] && [ "$DEV_TOKEN" = "$PWA_TOKEN" ]; then
  echo "WORKER_DEV_AUTH_TOKEN must be distinct from PWA_AUTH_TOKEN in ${ENV_FILE}." >&2
  exit 1
fi

PROD_WORKER_TOKEN="$(env_value WORKER_AUTH_TOKEN "$ENV_FILE")"
if [ -n "$PROD_WORKER_TOKEN" ] && [ "$DEV_TOKEN" = "$PROD_WORKER_TOKEN" ]; then
  echo "WORKER_DEV_AUTH_TOKEN must be distinct from WORKER_AUTH_TOKEN in ${ENV_FILE}." >&2
  exit 1
fi

exit 0
