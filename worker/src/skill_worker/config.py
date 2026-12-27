from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping


class ConfigError(ValueError):
    """Worker configuration is missing or invalid; startup must fail closed."""


@dataclass(frozen=True)
class WorkerConfig:
    auth_token: str
    workspace_root: Path = Path("/workspace")
    home_dir: Path = Path("/home/worker")
    default_timeout_seconds: float = 300.0
    max_timeout_seconds: float = 3600.0
    max_concurrency: int = 1
    queue_timeout_seconds: float = 5.0
    max_output_bytes: int = 16 * 1024 * 1024
    heartbeat_seconds: float = 10.0
    terminate_grace_seconds: float = 2.0
    cleanup_verify_timeout_seconds: float = 5.0
    host: str = "0.0.0.0"
    port: int = 8787
    tz: str = "UTC"
    test_fail_cleanup_verification: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.auth_token, str) or not self.auth_token.strip():
            raise ConfigError("WORKER_AUTH_TOKEN is required and must be non-empty")
        if not isinstance(self.workspace_root, Path):
            object.__setattr__(self, "workspace_root", Path(self.workspace_root))
        if not isinstance(self.home_dir, Path):
            object.__setattr__(self, "home_dir", Path(self.home_dir))
        _require_positive("default_timeout_seconds", self.default_timeout_seconds)
        _require_positive("max_timeout_seconds", self.max_timeout_seconds)
        if self.default_timeout_seconds > self.max_timeout_seconds:
            raise ConfigError(
                "default timeout must not exceed max timeout"
            )
        if not isinstance(self.max_concurrency, int) or isinstance(
            self.max_concurrency, bool
        ) or self.max_concurrency < 1:
            raise ConfigError("max concurrency must be an integer >= 1")
        _require_non_negative("queue_timeout_seconds", self.queue_timeout_seconds)
        if not isinstance(self.max_output_bytes, int) or isinstance(
            self.max_output_bytes, bool
        ) or self.max_output_bytes < 1:
            raise ConfigError("max output bytes must be an integer >= 1")
        _require_positive("heartbeat_seconds", self.heartbeat_seconds)
        _require_non_negative("terminate_grace_seconds", self.terminate_grace_seconds)
        _require_positive(
            "cleanup_verify_timeout_seconds", self.cleanup_verify_timeout_seconds
        )
        if not isinstance(self.test_fail_cleanup_verification, bool):
            raise ConfigError("test cleanup failure flag must be a boolean")
        if not isinstance(self.port, int) or isinstance(self.port, bool) or not (
            0 <= self.port <= 65535
        ):
            raise ConfigError("port must be an integer between 0 and 65535")


def _require_positive(name: str, value: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{name} must be a number")
    if not math.isfinite(value) or value <= 0:
        raise ConfigError(f"{name} must be a positive finite number")


def _require_non_negative(name: str, value: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{name} must be a number")
    if not math.isfinite(value) or value < 0:
        raise ConfigError(f"{name} must be a non-negative finite number")


def _read_float(
    env: Mapping[str, str], name: str, default: float, *, allow_zero: bool = False
) -> float:
    raw = env.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number") from exc
    if not math.isfinite(value) or value < 0 or (value == 0 and not allow_zero):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ConfigError(f"{name} must be a {qualifier} finite number")
    return value


def _read_int(
    env: Mapping[str, str], name: str, default: int, *, minimum: int
) -> int:
    raw = env.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer") from exc
    if value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}")
    return value


def config_from_env(env: Mapping[str, str] | None = None) -> WorkerConfig:
    source = os.environ if env is None else env
    token = source.get("WORKER_AUTH_TOKEN")
    if token is None or not token.strip():
        raise ConfigError("WORKER_AUTH_TOKEN is required and must be non-empty")
    pwa_token = source.get("PWA_AUTH_TOKEN")
    if pwa_token is not None and pwa_token.strip() and token == pwa_token:
        raise ConfigError("WORKER_AUTH_TOKEN must be distinct from PWA_AUTH_TOKEN")

    default_timeout = _read_float(
        source, "WORKER_DEFAULT_TIMEOUT_SECONDS", 300.0
    )
    max_timeout = _read_float(source, "WORKER_MAX_TIMEOUT_SECONDS", 3600.0)
    if default_timeout > max_timeout:
        raise ConfigError("default timeout must not exceed max timeout")

    workspace_root = Path(source.get("WORKER_WORKSPACE_ROOT", "/workspace"))
    home_dir = Path(source.get("WORKER_HOME_DIR", "/home/worker"))
    tz = source.get("WORKER_TZ", "UTC").strip() or "UTC"

    return WorkerConfig(
        auth_token=token,
        workspace_root=workspace_root,
        home_dir=home_dir,
        default_timeout_seconds=default_timeout,
        max_timeout_seconds=max_timeout,
        max_concurrency=_read_int(
            source, "WORKER_MAX_CONCURRENCY", 1, minimum=1
        ),
        queue_timeout_seconds=_read_float(
            source,
            "WORKER_QUEUE_TIMEOUT_SECONDS",
            5.0,
            allow_zero=True,
        ),
        max_output_bytes=_read_int(
            source,
            "WORKER_MAX_OUTPUT_BYTES",
            16 * 1024 * 1024,
            minimum=1,
        ),
        heartbeat_seconds=_read_float(
            source, "WORKER_HEARTBEAT_SECONDS", 10.0
        ),
        terminate_grace_seconds=_read_float(
            source,
            "WORKER_TERMINATE_GRACE_SECONDS",
            2.0,
            allow_zero=True,
        ),
        cleanup_verify_timeout_seconds=_read_float(
            source, "WORKER_CLEANUP_VERIFY_TIMEOUT_SECONDS", 5.0
        ),
        host=source.get("WORKER_HOST", "0.0.0.0"),
        port=_read_int(source, "WORKER_PORT", 8787, minimum=0),
        tz=tz,
    )
