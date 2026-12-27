# syntax=docker/dockerfile:1

# Generic skill execution worker image. No skill-specific packages or endpoints.
FROM python:3.12-slim-bookworm

COPY --from=ghcr.io/astral-sh/uv:0.12.23 /uv /uvx /usr/local/bin/

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/worker-venv \
    LANG=C.UTF-8

# General Linux toolchain for ordinary skills. Keep this list generic: skills
# install their own packages into persistent storage with pip, uv, or npm.
RUN apt-get update \
  && apt-get install -y --no-install-recommends \
    bash \
    ca-certificates \
    coreutils \
    curl \
    ffmpeg \
    git \
    jq \
    nodejs \
    npm \
    build-essential \
    pkg-config \
    procps \
    unzip \
    zip \
    xz-utils \
    bzip2 \
    util-linux \
  && rm -rf /var/lib/apt/lists/*

# Worker control server/runner in a root-owned read-only venv outside the
# command PATH. Commands use the system Python (no PEP 668 marker), pip, uv,
# and Node/npm from the image with user installs under /home/worker.
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev \
  && chmod -R a+rX /app /opt/worker-venv

# Configurable worker identity (runner + all commands). The control identity is
# fixed and distinct. The brief root bootstrap needs SETUID/SETGID only, which
# deployment configuration must grant (cap-drop ALL + cap-add SETUID/SETGID)
# together with no-new-privileges, a read-only root filesystem, a bounded /tmp
# tmpfs, and CPU/memory/PID limits.
ARG WORKER_UID=1000
ARG WORKER_GID=1000
ENV WORKER_UID=${WORKER_UID} \
    WORKER_GID=${WORKER_GID}
RUN set -eu; \
    case "$WORKER_UID:$WORKER_GID" in \
      0:*|*:0) echo "WORKER_UID/WORKER_GID must be non-root" >&2; exit 1 ;; \
    esac; \
    if [ "$WORKER_UID" = "10001" ] || [ "$WORKER_GID" = "10001" ]; then \
      echo "WORKER_UID/WORKER_GID must differ from the control identity" >&2; \
      exit 1; \
    fi; \
    groupadd --gid "$WORKER_GID" worker; \
    useradd --uid "$WORKER_UID" --gid "$WORKER_GID" \
      --home-dir /home/worker --no-create-home --shell /bin/bash worker; \
    groupadd --gid 10001 control; \
    useradd --uid 10001 --gid 10001 \
      --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin control; \
    mkdir -p /workspace/artifacts /workspace/skills /workspace/bin /home/worker; \
    chown "$WORKER_UID:$WORKER_GID" /workspace /workspace/artifacts /home/worker; \
    chmod 755 /workspace /workspace/artifacts /home/worker; \
    chown root:root /workspace/skills /workspace/bin; \
    chmod 555 /workspace/skills /workspace/bin

WORKDIR /workspace
EXPOSE 8787

# Health check drops to the unprivileged control identity before calling curl.
HEALTHCHECK --interval=10s --timeout=5s --start-period=15s --retries=5 \
  CMD ["setpriv", "--reuid=10001", "--regid=10001", "--clear-groups", "curl", "-fsS", "http://127.0.0.1:8787/healthz"]

CMD ["/opt/worker-venv/bin/skill-worker-bootstrap"]
