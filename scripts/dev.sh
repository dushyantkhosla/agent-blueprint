#!/usr/bin/env bash
# Local hot-reload dev server for the PWA + a dedicated dev voice gateway and
# execution worker/firewall. Source changes in app/src and workspace/soul.md
# apply without rebuilding images; gateway Python changes hot-reload via the
# bind-mounted src in compose.dev.yaml (uvicorn --reload). The dev gateway
# reaches this host dev server through host.docker.internal and is exposed only
# on loopback; the dev worker/firewall has its own containers, volumes,
# networks and token/credentials and publishes its control port on loopback.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# Load .env with Compose-compatible parsing and precedence (shell environment
# wins over .env; values are never evaluated as shell code). Secrets stay in
# the environment/private temp file and are not printed.
# shellcheck source=scripts/worker-env-lib.sh
source "$ROOT/scripts/worker-env-lib.sh"
load_dotenv_compose "$ROOT/.env"

# The host dev agent talks to the dev worker only. Validate the dedicated dev
# token before touching Docker or reusing any production worker settings.
if ! bash "$ROOT/scripts/check-worker-dev-env.sh" "$ROOT/.env"; then
  echo "Fix WORKER_DEV_AUTH_TOKEN in .env and re-run pnpm dev." >&2
  exit 1
fi

# Pick the first free port starting at DEV_PORT (default 5173) so other
# projects on 5173 do not collide.
APP_PORT="${DEV_PORT:-5173}"
port_in_use() {
  # lsof (macOS) preferred; ss (Linux) fallback — minimal servers may lack lsof.
  if command -v lsof >/dev/null 2>&1 && lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; then
    return 0
  fi
  if command -v ss >/dev/null 2>&1 && ss -tln 2>/dev/null | grep -Eq ":$1[[:space:]]"; then
    return 0
  fi
  return 1
}
while port_in_use "$APP_PORT"; do
  APP_PORT=$((APP_PORT + 1))
done
export APP_PORT
# Root .env sets PORT=3000 (prod); the harness log/URLs should name the dev port.
export PUBLIC_URL="http://localhost:${APP_PORT}"

export WORKSPACE_DIR="$ROOT/workspace"
export DATA_DIR="$ROOT/app/.dev-data"
mkdir -p "$DATA_DIR"

export VOICE_GATEWAY_DEV_PORT="${VOICE_GATEWAY_DEV_PORT:-8001}"
WORKER_DEV_PORT="${WORKER_DEV_PORT:-8002}"

# Start only the dev services from the root compose project + dev override.
# Prod agent/web/worker services are not touched.
# (rm first: clears any pre-compose manually-run *-dev containers. Production
# worker/worker-firewall names are never removed here.)
docker rm -f voice-gateway-dev worker-dev worker-firewall-dev >/dev/null 2>&1 || true
# External network/volumes (see docker-compose.yml): create if missing.
docker network create agent-net >/dev/null 2>&1 || true
docker volume create voice-gateway_voice_gateway_models >/dev/null
docker volume create voice-gateway_pi_durable_socket >/dev/null
sha256() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum; else shasum -a 256; fi
}
DEPS_HASH="$(cat voice-gateway/Dockerfile voice-gateway/pyproject.toml voice-gateway/uv.lock contracts/voice-contract.json | sha256 | awk '{print $1}')"
STAMP_FILE="$DATA_DIR/.voice-gateway-image.hash"
worker_deps_hash() {
  {
    cat worker/Dockerfile worker/pyproject.toml worker/uv.lock
    find worker/src worker/firewall -type f \
      -not -path '*/__pycache__/*' -not -name '*.pyc' -print \
      | LC_ALL=C sort \
      | while IFS= read -r file; do cat "$file"; done
  } | sha256 | awk '{print $1}'
}
WORKER_DEPS_HASH="$(worker_deps_hash)"
WORKER_STAMP_FILE="$DATA_DIR/.skill-worker-dev-image.hash"
BUILD_FLAG=""
if ! docker image inspect voice-gateway:local >/dev/null 2>&1 \
  || [ ! -f "$STAMP_FILE" ] \
  || [ "$(cat "$STAMP_FILE")" != "$DEPS_HASH" ] \
  || ! docker image inspect skill-worker-dev:local >/dev/null 2>&1 \
  || ! docker image inspect skill-worker-firewall-dev:local >/dev/null 2>&1 \
  || [ ! -f "$WORKER_STAMP_FILE" ] \
  || [ "$(cat "$WORKER_STAMP_FILE")" != "$WORKER_DEPS_HASH" ]; then
  BUILD_FLAG="--build"
fi
# shellcheck disable=SC2086 # BUILD_FLAG is either empty or "--build"
# Compose interpolates the merged file for unselected production services too;
# satisfy the required production token with a dev-only placeholder when it is
# absent so pnpm dev does not depend on production secrets. The placeholder is
# scoped to this compose call, and no production service is selected or started.
WORKER_AUTH_TOKEN="${WORKER_AUTH_TOKEN:-dev-compose-unused-placeholder}" \
  docker compose -f docker-compose.yml -f compose.dev.yaml up -d $BUILD_FLAG \
  voice-gateway worker-firewall-dev worker-dev
printf '%s' "$DEPS_HASH" > "$STAMP_FILE"
printf '%s' "$WORKER_DEPS_HASH" > "$WORKER_STAMP_FILE"

echo "Dev voice gateway: ws://127.0.0.1:${VOICE_GATEWAY_DEV_PORT} -> http://host.docker.internal:${APP_PORT}"
echo "Dev execution worker: http://127.0.0.1:${WORKER_DEV_PORT} (separate dev container/volumes/token)"
echo "Dev PWA + agent:   http://localhost:${APP_PORT}  (data: app/.dev-data)"
cd "$ROOT/app"
# Hand the host dev agent the dev worker endpoint and dev bearer token.
# Worker-scoped credentials stay in the worker container, never in the host
# agent's environment; production token/credential values are not inherited.
DEV_AUTH_TOKEN_VALUE="$WORKER_DEV_AUTH_TOKEN"
unset WORKER_CREDENTIALS WORKER_DEV_CREDENTIALS WORKER_DEV_AUTH_TOKEN
exec env \
  VOICE_GATEWAY_DEV_URL="http://127.0.0.1:${VOICE_GATEWAY_DEV_PORT}" \
  WORKER_URL="http://127.0.0.1:${WORKER_DEV_PORT}" \
  WORKER_AUTH_TOKEN="$DEV_AUTH_TOKEN_VALUE" \
  npm run dev -- --host 127.0.0.1 --port "$APP_PORT" --strictPort
