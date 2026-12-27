from __future__ import annotations

import os
import socket
import sys
from dataclasses import dataclass, replace
from typing import Mapping

from skill_worker.config import (
    ConfigError,
    RunnerConfig,
    WorkerConfig,
    config_from_env,
    control_env_from_config,
    runner_config_from_env,
    runner_env_from_config,
)
from skill_worker.hardening import (
    disable_core_dumps_and_tracing,
    enable_no_new_privs,
)


@dataclass(frozen=True)
class BootstrapIdentity:
    worker_uid: int = 1000
    worker_gid: int = 1000
    control_uid: int = 10001
    control_gid: int = 10001
    test_same_uid: bool = False


def _read_identity_int(
    env: Mapping[str, str], name: str, default: int
) -> int:
    raw = env.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer") from exc
    return value


def identity_from_env(env: Mapping[str, str] | None = None) -> BootstrapIdentity:
    source = os.environ if env is None else env
    identity = BootstrapIdentity(
        worker_uid=_read_identity_int(source, "WORKER_UID", 1000),
        worker_gid=_read_identity_int(source, "WORKER_GID", 1000),
        control_uid=_read_identity_int(source, "WORKER_CONTROL_UID", 10001),
        control_gid=_read_identity_int(source, "WORKER_CONTROL_GID", 10001),
        test_same_uid=source.get("WORKER_BOOTSTRAP_TEST_SAME_UID") == "1",
    )
    for label, value in (
        ("WORKER_UID", identity.worker_uid),
        ("WORKER_GID", identity.worker_gid),
        ("WORKER_CONTROL_UID", identity.control_uid),
        ("WORKER_CONTROL_GID", identity.control_gid),
    ):
        if value <= 0:
            raise ConfigError(f"{label} must be a positive integer")
    if identity.worker_uid == identity.control_uid:
        raise ConfigError("worker and control UIDs must be distinct")
    return identity


def _drop_privileges(uid: int, gid: int) -> None:
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)
    if os.geteuid() != uid or os.getegid() != gid:
        raise RuntimeError("identity switch failed")


def _exec_child(
    module: str,
    env: Mapping[str, str],
    *,
    uid: int | None,
    gid: int | None,
) -> None:
    try:
        if uid is not None and gid is not None:
            _drop_privileges(uid, gid)
        enable_no_new_privs()
        disable_core_dumps_and_tracing()
        os.execve(
            sys.executable,
            [sys.executable, "-I", "-u", "-m", module],
            dict(env),
        )
    except BaseException:
        os._exit(127)


def main() -> None:
    source = os.environ
    try:
        control_config = config_from_env(source)
        runner_config = runner_config_from_env(source)
        identity = identity_from_env(source)
    except ConfigError as exc:
        print(f"skill-worker bootstrap: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc

    switching = not identity.test_same_uid
    if switching and os.geteuid() != 0:
        print(
            "skill-worker bootstrap: root is required to separate worker and control identities",
            file=sys.stderr,
        )
        raise SystemExit(2)

    runner_sock, control_sock = socket.socketpair(
        socket.AF_UNIX, socket.SOCK_STREAM
    )
    runner_fd = runner_sock.fileno()
    control_fd = control_sock.fileno()
    try:
        pid = os.fork()
    except OSError:
        runner_sock.close()
        control_sock.close()
        print(
            "skill-worker bootstrap: failed to start command runner",
            file=sys.stderr,
        )
        raise SystemExit(2)

    if pid == 0:
        control_sock.close()
        runner_env = runner_env_from_config(
            replace(runner_config, ipc_fd=runner_fd)
        )
        try:
            os.set_inheritable(runner_fd, True)
        except OSError:
            os._exit(127)
        _exec_child(
            "skill_worker.runner",
            runner_env,
            uid=identity.worker_uid if switching else None,
            gid=identity.worker_gid if switching else None,
        )
        os._exit(127)

    runner_sock.close()
    control_env = control_env_from_config(
        replace(control_config, ipc_fd=control_fd)
    )
    os.set_inheritable(control_fd, True)
    _exec_child(
        "skill_worker.server",
        control_env,
        uid=identity.control_uid if switching else None,
        gid=identity.control_gid if switching else None,
    )
    os._exit(127)


if __name__ == "__main__":
    main()
