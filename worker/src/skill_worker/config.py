from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

SYSTEM_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

_ENVIRONMENT_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_FIXED_ENVIRONMENT_NAMES = frozenset(
    {
        "HOME",
        "USER",
        "TMPDIR",
        "LANG",
        "TZ",
        "PIP_USER",
        "PYTHONDONTWRITEBYTECODE",
        "UV_CACHE_DIR",
        "UV_TOOL_DIR",
        "UV_TOOL_BIN_DIR",
        "NPM_CONFIG_PREFIX",
        "NPM_CONFIG_CACHE",
        "XDG_CACHE_HOME",
        "XDG_CONFIG_HOME",
        "PATH",
        "BASH_ENV",
        "ENV",
    }
)
_RESERVED_CREDENTIAL_NAMES = _FIXED_ENVIRONMENT_NAMES | frozenset(
    {
        "WORKER_AUTH_TOKEN",
        "WORKER_DEV_AUTH_TOKEN",
        "WORKER_CREDENTIALS",
        "WORKER_DEV_CREDENTIALS",
        "PWA_AUTH_TOKEN",
        "PI_DURABLE_TOKEN",
        "WORKER_IPC_FD",
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "LD_AUDIT",
        "SHELLOPTS",
        "BASHOPTS",
        "IFS",
        "CDPATH",
        "GLOBIGNORE",
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONSTARTUP",
        "PYTHONUSERBASE",
        "PYTHONINSPECT",
        "PYTHONWARNINGS",
        "NODE_OPTIONS",
        "NODE_PATH",
    }
)
_RESERVED_CREDENTIAL_PREFIXES = ("WORKER_", "PWA_", "LD_", "BASH_FUNC_")


class ConfigError(ValueError):
    """Worker configuration is missing or invalid; startup must fail closed."""


def _validate_credential_name(name: object) -> str:
    if not isinstance(name, str) or not _ENVIRONMENT_NAME.match(name):
        raise ConfigError(
            "WORKER_CREDENTIALS contains an invalid environment variable name"
        )
    if name in _RESERVED_CREDENTIAL_NAMES or name.startswith(
        _RESERVED_CREDENTIAL_PREFIXES
    ):
        raise ConfigError(
            f"WORKER_CREDENTIALS must not set reserved variable {name}"
        )
    return name


def validate_credentials_mapping(credentials: Mapping[str, Any]) -> dict[str, str]:
    if not isinstance(credentials, Mapping):
        raise ConfigError("WORKER_CREDENTIALS must be a JSON object")
    validated: dict[str, str] = {}
    for raw_name, raw_value in credentials.items():
        name = _validate_credential_name(raw_name)
        if not isinstance(raw_value, str):
            raise ConfigError(
                f"WORKER_CREDENTIALS value for {name} must be a string"
            )
        if "\x00" in raw_value:
            raise ConfigError(
                f"WORKER_CREDENTIALS value for {name} must not contain NUL"
            )
        validated[name] = raw_value
    return validated


def _reject_json_constant(_value: str) -> Any:
    raise ValueError("non-finite JSON constant")


def parse_credentials_json(raw: str | None) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, str) or raw.strip() == "":
        raise ConfigError("WORKER_CREDENTIALS must be a JSON object")
    try:
        payload = json.loads(raw, parse_constant=_reject_json_constant)
    except (ValueError, TypeError) as exc:
        raise ConfigError("WORKER_CREDENTIALS must be a JSON object") from exc
    if not isinstance(payload, dict):
        raise ConfigError("WORKER_CREDENTIALS must be a JSON object")
    return validate_credentials_mapping(payload)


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
    response_send_timeout_seconds: float = 30.0
    heartbeat_seconds: float = 10.0
    terminate_grace_seconds: float = 2.0
    cleanup_verify_timeout_seconds: float = 5.0
    test_fail_cleanup_verification: bool = False
    host: str = "0.0.0.0"
    port: int = 8787
    tz: str = "UTC"
    ipc_fd: int | None = None
    firewall_lease_path: Path | None = None
    firewall_lease_max_age_seconds: float = 10.0
    firewall_lease_check_interval_seconds: float = 1.0
    firewall_startup_timeout_seconds: float = 30.0

    def __post_init__(self) -> None:
        if not isinstance(self.auth_token, str) or not self.auth_token.strip():
            raise ConfigError("WORKER_AUTH_TOKEN is required and must be non-empty")
        if not isinstance(self.workspace_root, Path):
            object.__setattr__(self, "workspace_root", Path(self.workspace_root))
        if not isinstance(self.home_dir, Path):
            object.__setattr__(self, "home_dir", Path(self.home_dir))
        if self.firewall_lease_path is not None:
            if not isinstance(self.firewall_lease_path, (str, Path)):
                raise ConfigError("WORKER_FIREWALL_LEASE_PATH must be a path")
            object.__setattr__(
                self, "firewall_lease_path", Path(self.firewall_lease_path)
            )
            if not os.fspath(self.firewall_lease_path).strip():
                raise ConfigError("WORKER_FIREWALL_LEASE_PATH must be non-empty")
        _require_positive(
            "firewall_lease_max_age_seconds", self.firewall_lease_max_age_seconds
        )
        _require_positive(
            "firewall_lease_check_interval_seconds",
            self.firewall_lease_check_interval_seconds,
        )
        _require_positive(
            "firewall_startup_timeout_seconds", self.firewall_startup_timeout_seconds
        )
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
        _require_positive(
            "response_send_timeout_seconds", self.response_send_timeout_seconds
        )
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
        if self.ipc_fd is not None and (
            not isinstance(self.ipc_fd, int)
            or isinstance(self.ipc_fd, bool)
            or self.ipc_fd < 0
        ):
            raise ConfigError("WORKER_IPC_FD must be a non-negative integer")


@dataclass(frozen=True)
class RunnerConfig:
    workspace_root: Path = Path("/workspace")
    home_dir: Path = Path("/home/worker")
    max_output_bytes: int = 16 * 1024 * 1024
    heartbeat_seconds: float = 10.0
    terminate_grace_seconds: float = 2.0
    cleanup_verify_timeout_seconds: float = 5.0
    test_fail_cleanup_verification: bool = False
    tz: str = "UTC"
    credentials: Mapping[str, str] = field(default_factory=dict)
    ipc_fd: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.workspace_root, Path):
            object.__setattr__(self, "workspace_root", Path(self.workspace_root))
        if not isinstance(self.home_dir, Path):
            object.__setattr__(self, "home_dir", Path(self.home_dir))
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
        object.__setattr__(
            self,
            "credentials",
            validate_credentials_mapping(self.credentials),
        )
        if self.ipc_fd is not None and (
            not isinstance(self.ipc_fd, int)
            or isinstance(self.ipc_fd, bool)
            or self.ipc_fd < 0
        ):
            raise ConfigError("WORKER_IPC_FD must be a non-negative integer")

    @property
    def redaction_secrets(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                {value for value in self.credentials.values() if value},
                key=len,
                reverse=True,
            )
        )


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
    if "WORKER_CREDENTIALS" in source:
        parse_credentials_json(source.get("WORKER_CREDENTIALS"))

    default_timeout = _read_float(
        source, "WORKER_DEFAULT_TIMEOUT_SECONDS", 300.0
    )
    max_timeout = _read_float(source, "WORKER_MAX_TIMEOUT_SECONDS", 3600.0)
    if default_timeout > max_timeout:
        raise ConfigError("default timeout must not exceed max timeout")

    workspace_root = Path(source.get("WORKER_WORKSPACE_ROOT", "/workspace"))
    home_dir = Path(source.get("WORKER_HOME_DIR", "/home/worker"))
    tz = source.get("WORKER_TZ", "UTC").strip() or "UTC"
    lease_path_raw = source.get(
        "WORKER_FIREWALL_LEASE_PATH", "/run/worker-firewall/lease.json"
    )
    if not isinstance(lease_path_raw, str) or not lease_path_raw.strip():
        raise ConfigError("WORKER_FIREWALL_LEASE_PATH must be non-empty")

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
        response_send_timeout_seconds=_read_float(
            source,
            "WORKER_RESPONSE_SEND_TIMEOUT_SECONDS",
            30.0,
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
        ipc_fd=_read_optional_int(source, "WORKER_IPC_FD", minimum=0),
        firewall_lease_path=Path(lease_path_raw),
        firewall_lease_max_age_seconds=_read_float(
            source, "WORKER_FIREWALL_LEASE_MAX_AGE_SECONDS", 10.0
        ),
        firewall_lease_check_interval_seconds=_read_float(
            source, "WORKER_FIREWALL_LEASE_CHECK_INTERVAL_SECONDS", 1.0
        ),
        firewall_startup_timeout_seconds=_read_float(
            source, "WORKER_FIREWALL_STARTUP_TIMEOUT_SECONDS", 30.0
        ),
    )


def runner_config_from_env(env: Mapping[str, str] | None = None) -> RunnerConfig:
    source = os.environ if env is None else env
    tz = source.get("WORKER_TZ", "UTC").strip() or "UTC"
    return RunnerConfig(
        workspace_root=Path(source.get("WORKER_WORKSPACE_ROOT", "/workspace")),
        home_dir=Path(source.get("WORKER_HOME_DIR", "/home/worker")),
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
        tz=tz,
        credentials=parse_credentials_json(source.get("WORKER_CREDENTIALS")),
        ipc_fd=_read_optional_int(source, "WORKER_IPC_FD", minimum=0),
    )


def _read_optional_int(
    env: Mapping[str, str], name: str, *, minimum: int
) -> int | None:
    raw = env.get(name)
    if raw is None or raw == "":
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer") from exc
    if value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}")
    return value


def _float_text(value: float) -> str:
    return str(float(value))


def control_env_from_config(config: WorkerConfig) -> dict[str, str]:
    env = {
        "WORKER_AUTH_TOKEN": config.auth_token,
        "WORKER_WORKSPACE_ROOT": os.fspath(config.workspace_root),
        "WORKER_HOME_DIR": os.fspath(config.home_dir),
        "WORKER_DEFAULT_TIMEOUT_SECONDS": _float_text(config.default_timeout_seconds),
        "WORKER_MAX_TIMEOUT_SECONDS": _float_text(config.max_timeout_seconds),
        "WORKER_MAX_CONCURRENCY": str(config.max_concurrency),
        "WORKER_QUEUE_TIMEOUT_SECONDS": _float_text(config.queue_timeout_seconds),
        "WORKER_MAX_OUTPUT_BYTES": str(config.max_output_bytes),
        "WORKER_RESPONSE_SEND_TIMEOUT_SECONDS": _float_text(
            config.response_send_timeout_seconds
        ),
        "WORKER_HEARTBEAT_SECONDS": _float_text(config.heartbeat_seconds),
        "WORKER_TERMINATE_GRACE_SECONDS": _float_text(
            config.terminate_grace_seconds
        ),
        "WORKER_CLEANUP_VERIFY_TIMEOUT_SECONDS": _float_text(
            config.cleanup_verify_timeout_seconds
        ),
        "WORKER_HOST": config.host,
        "WORKER_PORT": str(config.port),
        "WORKER_TZ": config.tz,
        "WORKER_FIREWALL_LEASE_MAX_AGE_SECONDS": _float_text(
            config.firewall_lease_max_age_seconds
        ),
        "WORKER_FIREWALL_LEASE_CHECK_INTERVAL_SECONDS": _float_text(
            config.firewall_lease_check_interval_seconds
        ),
        "WORKER_FIREWALL_STARTUP_TIMEOUT_SECONDS": _float_text(
            config.firewall_startup_timeout_seconds
        ),
    }
    if config.firewall_lease_path is not None:
        env["WORKER_FIREWALL_LEASE_PATH"] = os.fspath(config.firewall_lease_path)
    if config.ipc_fd is not None:
        env["WORKER_IPC_FD"] = str(config.ipc_fd)
    return env


def runner_env_from_config(config: RunnerConfig) -> dict[str, str]:
    env = {
        "WORKER_WORKSPACE_ROOT": os.fspath(config.workspace_root),
        "WORKER_HOME_DIR": os.fspath(config.home_dir),
        "WORKER_MAX_OUTPUT_BYTES": str(config.max_output_bytes),
        "WORKER_HEARTBEAT_SECONDS": _float_text(config.heartbeat_seconds),
        "WORKER_TERMINATE_GRACE_SECONDS": _float_text(
            config.terminate_grace_seconds
        ),
        "WORKER_CLEANUP_VERIFY_TIMEOUT_SECONDS": _float_text(
            config.cleanup_verify_timeout_seconds
        ),
        "WORKER_TZ": config.tz,
        "WORKER_CREDENTIALS": json.dumps(
            dict(config.credentials), ensure_ascii=False, separators=(",", ":")
        ),
        "PATH": SYSTEM_PATH,
    }
    if config.ipc_fd is not None:
        env["WORKER_IPC_FD"] = str(config.ipc_fd)
    return env
