#!/usr/bin/env bash
# Validate the required production worker auth token in the root .env.
# Usage: scripts/check-worker-env.sh [env-file]   (default: .env)
# Prints variable names only, never values.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/worker-env-lib.sh
source "$SCRIPT_DIR/worker-env-lib.sh"

ENV_FILE="${1:-.env}"

WORKER_TOKEN="$(env_value WORKER_AUTH_TOKEN "$ENV_FILE")"
if [[ "$WORKER_TOKEN" =~ ^[[:space:]]*$ ]]; then
  echo "WORKER_AUTH_TOKEN is required in ${ENV_FILE} and must be non-empty." >&2
  echo "Generate a dedicated token (for example: openssl rand -hex 24) and set WORKER_AUTH_TOKEN in ${ENV_FILE}." >&2
  exit 1
fi

PWA_TOKEN="$(env_value PWA_AUTH_TOKEN "$ENV_FILE")"
if [ -n "$PWA_TOKEN" ] && [ "$WORKER_TOKEN" = "$PWA_TOKEN" ]; then
  echo "WORKER_AUTH_TOKEN must be distinct from PWA_AUTH_TOKEN in ${ENV_FILE}." >&2
  exit 1
fi

exit 0
