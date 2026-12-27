from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest

from skill_worker.bootstrap import identity_from_env
from skill_worker.config import (
    ConfigError,
    config_from_env,
    control_env_from_config,
    runner_config_from_env,
    runner_env_from_config,
)

from conftest import AUTH_HEADERS, TOKEN, collect_ndjson, fresh_lease_env

WORKER_DIR = Path(__file__).resolve().parents[1]
PWA_SECRET = "pwa-agent-secret-do-not-leak"
AGENT_KEY_SECRET = "agent-provider-key-do-not-leak"
CREDENTIAL_SECRET = "worker-credential-do-not-leak"


@dataclass
class BootstrapWorker:
    process: subprocess.Popen[str]
    url: str
    port: int
    tmp_path: Path

    async def stop(self) -> tuple[str, str]:
        self.process.terminate()
        try:
            return self.process.communicate(timeout=8)
        except subprocess.TimeoutExpired:
            self.process.kill()
            return self.process.communicate(timeout=8)


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def bootstrap_env(
    tmp_path: Path,
    port: int,
    *,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    (tmp_path / "home").mkdir(parents=True, exist_ok=True)
    (tmp_path / "artifacts").mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PYTHONPATH": str(WORKER_DIR / "src"),
        "WORKER_AUTH_TOKEN": TOKEN,
        "WORKER_WORKSPACE_ROOT": str(tmp_path),
        "WORKER_HOME_DIR": str(tmp_path / "home"),
        "WORKER_HOST": "127.0.0.1",
        "WORKER_PORT": str(port),
        "WORKER_BOOTSTRAP_TEST_SAME_UID": "1",
        "PWA_AUTH_TOKEN": PWA_SECRET,
        "OPENAI_API_KEY": AGENT_KEY_SECRET,
        "OPENROUTER_API_KEY": AGENT_KEY_SECRET,
        **fresh_lease_env(tmp_path),
    }
    if extra:
        env.update(extra)
    return env


def start_bootstrap_worker(
    tmp_path: Path,
    *,
    credentials: dict[str, str] | None = None,
    extra_env: dict[str, str] | None = None,
    capture_output: bool = False,
) -> BootstrapWorker:
    port = _free_port()
    extra = {
        "WORKER_CREDENTIALS": json.dumps(
            credentials or {"SPLIT_SECRET": CREDENTIAL_SECRET}
        )
    }
    extra.update(extra_env or {})
    env = bootstrap_env(tmp_path, port, extra=extra)
    process = subprocess.Popen(
        [sys.executable, "-m", "skill_worker.bootstrap"],
        cwd=WORKER_DIR,
        env=env,
        stdout=subprocess.PIPE if capture_output else subprocess.DEVNULL,
        stderr=subprocess.PIPE if capture_output else subprocess.DEVNULL,
        text=True,
    )
    deadline = time.monotonic() + 15
    ready = False
    while time.monotonic() < deadline:
        if process.poll() is not None:
            break
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/healthz", timeout=0.5
            ) as response:
                if response.status == 200:
                    ready = True
                    break
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.05)
    if not ready:
        process.terminate()
        try:
            stdout, stderr = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate(timeout=5)
        raise AssertionError(
            f"bootstrap worker did not become ready: {stdout!r} {stderr!r}"
        )
    return BootstrapWorker(process=process, url=f"http://127.0.0.1:{port}", port=port, tmp_path=tmp_path)


def run_bootstrap_entrypoint(env_overrides: dict[str, str]) -> tuple[int, str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PYTHONPATH": str(WORKER_DIR / "src"),
        **env_overrides,
    }
    result = subprocess.run(
        [sys.executable, "-m", "skill_worker.bootstrap"],
        cwd=WORKER_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    return result.returncode, result.stdout, result.stderr


def test_bootstrap_child_environments_route_secrets_only_to_intended_process():
    control_config = config_from_env(
        {
            "WORKER_AUTH_TOKEN": TOKEN,
            "PWA_AUTH_TOKEN": PWA_SECRET,
            "OPENAI_API_KEY": AGENT_KEY_SECRET,
        }
    )
    runner_config = runner_config_from_env(
        {
            "WORKER_CREDENTIALS": json.dumps(
                {"OPENROUTER_API_KEY": CREDENTIAL_SECRET}
            ),
            "OPENAI_API_KEY": AGENT_KEY_SECRET,
            "PWA_AUTH_TOKEN": PWA_SECRET,
        }
    )
    control_env = control_env_from_config(control_config)
    runner_env = runner_env_from_config(runner_config)

    assert control_env["WORKER_AUTH_TOKEN"] == TOKEN
    assert "WORKER_CREDENTIALS" not in control_env
    assert CREDENTIAL_SECRET not in control_env.values()
    assert AGENT_KEY_SECRET not in control_env.values()
    assert PWA_SECRET not in control_env.values()

    assert "WORKER_AUTH_TOKEN" not in runner_env
    assert TOKEN not in runner_env.values()
    assert PWA_SECRET not in runner_env.values()
    assert AGENT_KEY_SECRET not in runner_env.values()
    assert json.loads(runner_env["WORKER_CREDENTIALS"]) == {
        "OPENROUTER_API_KEY": CREDENTIAL_SECRET
    }


def test_bootstrap_identity_configuration_rejects_shared_or_root_ids():
    assert identity_from_env({}).worker_uid == 1000
    assert identity_from_env({}).control_uid == 10001
    with pytest.raises(ConfigError):
        identity_from_env({"WORKER_UID": "0"})
    with pytest.raises(ConfigError):
        identity_from_env({"WORKER_CONTROL_UID": "1000"})
    with pytest.raises(ConfigError):
        identity_from_env({"WORKER_CONTROL_GID": "not-a-number"})


@pytest.mark.parametrize(
    "credentials",
    [
        "",
        "{broken",
        "[]",
        '{"PATH":"/tmp"}',
        '{"WORKER_AUTH_TOKEN":"same"}',
        '{"HOME":"/tmp"}',
        '{"TMPDIR":"/tmp"}',
        '{"BAD-NAME":"value"}',
        '{"NUMBER":12}',
    ],
)
def test_bootstrap_fails_closed_before_listening_on_invalid_credentials(
    credentials: str,
):
    port = _free_port()
    returncode, stdout, stderr = run_bootstrap_entrypoint(
        {
            "WORKER_AUTH_TOKEN": TOKEN,
            "WORKER_HOST": "127.0.0.1",
            "WORKER_PORT": str(port),
            "WORKER_CREDENTIALS": credentials,
        }
    )
    assert returncode != 0
    assert stdout == ""
    assert "WORKER_CREDENTIALS" in stderr or "WORKER_AUTH_TOKEN" in stderr
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.settimeout(0.5)
    try:
        with pytest.raises(OSError):
            probe.connect(("127.0.0.1", port))
    finally:
        probe.close()


@pytest.mark.parametrize("token_value", [None, "", "   "])
def test_bootstrap_refuses_to_start_when_worker_token_missing(
    token_value: str | None,
):
    port = _free_port()
    overrides = {
        "WORKER_HOST": "127.0.0.1",
        "WORKER_PORT": str(port),
    }
    if token_value is not None:
        overrides["WORKER_AUTH_TOKEN"] = token_value
    returncode, stdout, stderr = run_bootstrap_entrypoint(overrides)
    assert returncode != 0
    assert stdout == ""
    assert "WORKER_AUTH_TOKEN" in stderr
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.settimeout(0.5)
    try:
        with pytest.raises(OSError):
            probe.connect(("127.0.0.1", port))
    finally:
        probe.close()


def test_bootstrap_invalid_credentials_error_does_not_echo_secret_value():
    port = _free_port()
    returncode, stdout, stderr = run_bootstrap_entrypoint(
        {
            "WORKER_AUTH_TOKEN": TOKEN,
            "WORKER_HOST": "127.0.0.1",
            "WORKER_PORT": str(port),
            "WORKER_CREDENTIALS": '{"PATH":"super-secret-value-must-not-print"',
        }
    )
    assert returncode != 0
    assert "super-secret-value-must-not-print" not in stdout
    assert "super-secret-value-must-not-print" not in stderr


@pytest.mark.asyncio
async def test_commands_cannot_read_control_or_runner_memory_env_fds_or_ipc(
    tmp_path: Path,
):
    running = start_bootstrap_worker(
        tmp_path,
        credentials={"SPLIT_SECRET": CREDENTIAL_SECRET},
    )
    control_pid = running.process.pid
    marker = tmp_path / "unauthorized-api-marker"
    command = f"""
set +e
if cat /proc/{control_pid}/environ >/dev/null 2>&1; then echo READ_CONTROL_ENVIRON; else echo DENIED_CONTROL_ENVIRON; fi
if cat /proc/{control_pid}/mem >/dev/null 2>&1; then echo READ_CONTROL_MEM; else echo DENIED_CONTROL_MEM; fi
if ls /proc/{control_pid}/fd >/dev/null 2>&1; then echo READ_CONTROL_FD; else echo DENIED_CONTROL_FD; fi
if cat /proc/$PPID/environ >/dev/null 2>&1; then echo READ_RUNNER_ENVIRON; else echo DENIED_RUNNER_ENVIRON; fi
if ls /proc/$PPID/fd >/dev/null 2>&1; then echo READ_RUNNER_FD; else echo DENIED_RUNNER_FD; fi
for fd in /proc/self/fd/*; do
  target=$(readlink "$fd" 2>/dev/null) || continue
  case "$target" in socket:*) echo "COMMAND_HAS_SOCKET_FD:$target";; esac
done
[ -n "${{WORKER_AUTH_TOKEN+x}}" ] && echo HAS_WORKER_AUTH_TOKEN
[ -n "${{PWA_AUTH_TOKEN+x}}" ] && echo HAS_PWA_AUTH_TOKEN
[ -n "${{OPENAI_API_KEY+x}}" ] && echo HAS_AGENT_KEY
[ -n "${{WORKER_IPC_FD+x}}" ] && echo HAS_WORKER_IPC_FD
[ -n "${{WORKER_CREDENTIALS+x}}" ] && echo HAS_CREDENTIALS_JSON
printf 'noauth=%s\\n' "$(curl -sS -o /dev/null -w '%{{http_code}}' -X POST http://127.0.0.1:{running.port}/exec -H 'Content-Type: application/json' --data-binary '{{"command":"touch {marker.name}"}}')"
printf 'wrongauth=%s\\n' "$(curl -sS -o /dev/null -w '%{{http_code}}' -X POST http://127.0.0.1:{running.port}/exec -H 'Authorization: Bearer wrong-token' -H 'Content-Type: application/json' --data-binary '{{"command":"touch {marker.name}"}}')"
"""
    try:
        async with httpx.AsyncClient(
            base_url=running.url, timeout=15
        ) as client:
            async with client.stream(
                "POST",
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": command},
            ) as response:
                events, _ = await collect_ndjson(response)
    finally:
        stdout, stderr = await running.stop()

    text = "".join(
        event["data"] for event in events if event.get("type") == "output"
    )
    assert "DENIED_CONTROL_ENVIRON" in text
    assert "DENIED_CONTROL_MEM" in text
    assert "DENIED_CONTROL_FD" in text
    assert "DENIED_RUNNER_ENVIRON" in text
    assert "DENIED_RUNNER_FD" in text
    assert "READ_CONTROL_" not in text
    assert "READ_RUNNER_" not in text
    assert "COMMAND_HAS_SOCKET_FD" not in text
    assert "HAS_WORKER_AUTH_TOKEN" not in text
    assert "HAS_PWA_AUTH_TOKEN" not in text
    assert "HAS_AGENT_KEY" not in text
    assert "HAS_WORKER_IPC_FD" not in text
    assert "HAS_CREDENTIALS_JSON" not in text
    assert "noauth=401" in text
    assert "wrongauth=401" in text
    assert not marker.exists()
    assert TOKEN not in text
    assert CREDENTIAL_SECRET not in text
    assert PWA_SECRET not in text
    assert AGENT_KEY_SECRET not in text
    assert stdout is None or TOKEN not in stdout
    assert stderr is None or TOKEN not in stderr


@pytest.mark.asyncio
async def test_logs_never_include_secrets_headers_bodies_command_text_or_output(
    tmp_path: Path,
):
    running = start_bootstrap_worker(
        tmp_path,
        credentials={"LOGGED_SECRET": CREDENTIAL_SECRET},
        capture_output=True,
    )
    command_text = "echo command-text-marker-5743; printf '%s' 'output-marker-9911'"
    fake_header = "fake-bearer-header-marker-3322"
    malformed_body_marker = "malformed-body-marker-8822"
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=10) as client:
            bad_auth = await client.post(
                "/exec",
                headers={"Authorization": f"Bearer {fake_header}"},
                json={"command": command_text},
            )
            assert bad_auth.status_code == 401
            malformed = await client.post(
                "/exec",
                headers={
                    "Authorization": f"Bearer {TOKEN}",
                    "Content-Type": "application/json",
                },
                content=(
                    '{"command":"' + malformed_body_marker + '"'
                ).encode(),
            )
            assert malformed.status_code == 400
            async with client.stream(
                "POST",
                "/exec",
                headers={
                    "Authorization": f"Bearer {TOKEN}",
                    "X-Request-Marker": "header-marker-6600",
                },
                json={
                    "command": (
                        f"{command_text}; printf '%s' '{CREDENTIAL_SECRET}'; "
                        f"printf '%s' '{TOKEN}'"
                    )
                },
            ) as response:
                events, _ = await collect_ndjson(response)
    finally:
        stdout, stderr = await running.stop()

    output = "".join(
        event["data"] for event in events if event.get("type") == "output"
    )
    assert "command-text-marker-5743" in output
    assert "output-marker-9911" in output
    logs = (stdout or "") + (stderr or "")
    for forbidden in [
        TOKEN,
        PWA_SECRET,
        AGENT_KEY_SECRET,
        CREDENTIAL_SECRET,
        "command-text-marker-5743",
        "output-marker-9911",
        fake_header,
        malformed_body_marker,
        "header-marker-6600",
        "Authorization",
    ]:
        assert forbidden not in logs
