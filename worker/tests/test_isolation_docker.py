from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from conftest import AUTH_HEADERS, TOKEN, collect_ndjson
from skill_worker.lease import write_lease

WORKER_DIR = Path(__file__).resolve().parents[1]
DOCKER_ENABLED = os.environ.get("WORKER_TEST_DOCKER") == "1"
CREDENTIAL_SECRET = "docker-worker-credential-secret-5566"
PWA_SECRET = "docker-pwa-secret-7788"
AGENT_SECRET = "docker-agent-key-9900"


def _docker(*args: str, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


@pytest.mark.skipif(
    not DOCKER_ENABLED,
    reason="set WORKER_TEST_DOCKER=1 to run real-identity Docker isolation test",
)
def test_bootstrap_separates_identities_capabilities_and_secrets_in_container(
    tmp_path: Path,
):
    if shutil.which("docker") is None:
        pytest.skip("docker CLI is unavailable")
    check = _docker("info", "--format", "{{.ServerVersion}}", timeout=15)
    if check.returncode != 0:
        pytest.skip("docker daemon is unavailable")

    base = Path(os.environ.get("WORKER_TEST_DOCKER_DIR", str(tmp_path)))
    base.mkdir(parents=True, exist_ok=True)
    build_dir = base / "build"
    build_dir.mkdir(exist_ok=True)
    shutil.copy(WORKER_DIR / "pyproject.toml", build_dir / "pyproject.toml")
    if (build_dir / "src").exists():
        shutil.rmtree(build_dir / "src")
    shutil.copytree(WORKER_DIR / "src", build_dir / "src")
    (build_dir / "Dockerfile").write_text(
        "FROM python:3.12-slim\n"
        "COPY pyproject.toml /app/pyproject.toml\n"
        "COPY src /app/src\n"
        "RUN pip install --no-cache-dir /app\n"
        "WORKDIR /workspace\n",
        encoding="utf-8",
    )
    image = f"skill-worker-isolation-test:{os.getpid()}"
    built = _docker("build", "-t", image, str(build_dir), timeout=300)
    assert built.returncode == 0, built.stderr

    workspace = base / "workspace"
    home = base / "home"
    workspace.mkdir(exist_ok=True)
    (workspace / "artifacts").mkdir(exist_ok=True)
    home.mkdir(exist_ok=True)
    workspace.chmod(0o777)
    (workspace / "artifacts").chmod(0o777)
    home.chmod(0o777)
    lease_dir = base / "lease"
    lease_dir.mkdir(exist_ok=True)
    lease_dir.chmod(0o755)
    lease_file = lease_dir / "lease.json"
    write_lease(lease_file, sequence=1)
    lease_file.chmod(0o644)
    port = _free_port()
    name = f"skill-worker-isolation-test-{os.getpid()}"
    run = _docker(
        "run",
        "-d",
        "--name",
        name,
        "--cap-drop",
        "ALL",
        "--cap-add",
        "SETUID",
        "--cap-add",
        "SETGID",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,size=16m,mode=1777",
        "-v",
        f"{workspace}:/workspace",
        "-v",
        f"{home}:/home/worker",
        "-v",
        f"{lease_dir}:/run/worker-firewall:ro",
        "-p",
        f"127.0.0.1:{port}:8787",
        "-e",
        "WORKER_FIREWALL_LEASE_PATH=/run/worker-firewall/lease.json",
        "-e",
        "WORKER_FIREWALL_LEASE_MAX_AGE_SECONDS=3600",
        "-e",
        f"WORKER_AUTH_TOKEN={TOKEN}",
        "-e",
        f"WORKER_CREDENTIALS={json.dumps({'SPLIT_SECRET': CREDENTIAL_SECRET})}",
        "-e",
        f"PWA_AUTH_TOKEN={PWA_SECRET}",
        "-e",
        f"OPENAI_API_KEY={AGENT_SECRET}",
        image,
        "skill-worker-bootstrap",
        timeout=30,
    )
    assert run.returncode == 0, run.stderr
    try:
        deadline = time.monotonic() + 25
        ready = False
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/healthz", timeout=0.5
                ) as response:
                    if response.status == 200:
                        ready = True
                        break
            except (urllib.error.URLError, OSError):
                pass
            logs = _docker("logs", name, timeout=5)
            if "Traceback" in logs.stderr or "bootstrap:" in logs.stderr:
                pytest.fail(f"container failed to start: {logs.stderr}")
            time.sleep(0.1)
        assert ready, _docker("logs", name, timeout=5).stderr

        import asyncio

        async def run_checks() -> str:
            import httpx

            command = f"""
set +e
printf 'self-uid=%s\\n' "$(id -u)"
printf 'control-uid=%s\\n' "$(awk '/^Uid:/{{print $2}}' /proc/1/status)"
printf 'runner-uid=%s\\n' "$(awk '/^Uid:/{{print $2}}' /proc/$PPID/status)"
printf 'self-capeff=%s\\n' "$(awk '/^CapEff:/{{print $2}}' /proc/self/status)"
printf 'runner-capeff=%s\\n' "$(awk '/^CapEff:/{{print $2}}' /proc/$PPID/status)"
printf 'control-capeff=%s\\n' "$(awk '/^CapEff:/{{print $2}}' /proc/1/status)"
printf 'control-no-new-privs=%s\\n' "$(awk '/^NoNewPrivs:/{{print $2}}' /proc/1/status)"
if cat /proc/1/environ >/dev/null 2>&1; then echo READ_CONTROL_ENVIRON; else echo DENIED_CONTROL_ENVIRON; fi
if cat /proc/1/mem >/dev/null 2>&1; then echo READ_CONTROL_MEM; else echo DENIED_CONTROL_MEM; fi
if ls /proc/1/fd >/dev/null 2>&1; then echo READ_CONTROL_FD; else echo DENIED_CONTROL_FD; fi
if cat /proc/$PPID/environ >/dev/null 2>&1; then echo READ_RUNNER_ENVIRON; else echo DENIED_RUNNER_ENVIRON; fi
if ls /proc/$PPID/fd >/dev/null 2>&1; then echo READ_RUNNER_FD; else echo DENIED_RUNNER_FD; fi
if kill -0 1 2>/dev/null; then echo CAN_SIGNAL_CONTROL; else echo CANNOT_SIGNAL_CONTROL; fi
if kill -TERM 1 2>/dev/null; then echo SENT_SIGNAL_CONTROL; else echo CANNOT_SIGNAL_CONTROL_TERM; fi
for fd in /proc/self/fd/*; do
  target=$(readlink "$fd" 2>/dev/null) || continue
  case "$target" in socket:*) echo "COMMAND_HAS_SOCKET_FD:$target";; esac
done
[ -n "${{WORKER_AUTH_TOKEN+x}}" ] && echo HAS_WORKER_AUTH_TOKEN
[ -n "${{PWA_AUTH_TOKEN+x}}" ] && echo HAS_PWA_AUTH_TOKEN
[ -n "${{OPENAI_API_KEY+x}}" ] && echo HAS_AGENT_KEY
[ -n "${{WORKER_IPC_FD+x}}" ] && echo HAS_WORKER_IPC_FD
[ -n "${{WORKER_CREDENTIALS+x}}" ] && echo HAS_CREDENTIALS_JSON
test "${{SPLIT_SECRET-unset}}" = '{CREDENTIAL_SECRET}' && echo CREDENTIAL_PRESENT
printf 'cred-out='; printf '%s' '{CREDENTIAL_SECRET[:9]}'; sleep 0.2; printf '%s\\n' '{CREDENTIAL_SECRET[9:]}'
printf 'noauth=%s\\n' "$(python3 -c 'import urllib.request,urllib.error;\ntry:\n urllib.request.urlopen(urllib.request.Request(\"http://127.0.0.1:8787/exec\", data=b\"{{\\\"command\\\":\\\"touch api-marker\\\"}}\", headers={{\"Content-Type\":\"application/json\"}}))\nexcept urllib.error.HTTPError as e:\n print(e.code)')"
"""
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}", timeout=20
            ) as client:
                async with client.stream(
                    "POST",
                    "/exec",
                    headers=AUTH_HEADERS,
                    json={"command": command},
                ) as response:
                    assert response.status_code == 200
                    events, _ = await collect_ndjson(response)
            output = "".join(
                event["data"]
                for event in events
                if event.get("type") == "output"
            )
            terminal = [
                event
                for event in events
                if event.get("type") in {"exit", "error"}
            ]
            assert terminal == [{"type": "exit", "exit_code": 0}]
            return output

        output = asyncio.run(run_checks())
        assert "self-uid=1000" in output
        assert "runner-uid=1000" in output
        assert "control-uid=10001" in output
        assert "self-capeff=0000000000000000" in output
        assert "runner-capeff=0000000000000000" in output
        assert "control-capeff=0000000000000000" in output
        assert "control-no-new-privs=1" in output
        assert "DENIED_CONTROL_ENVIRON" in output
        assert "DENIED_CONTROL_MEM" in output
        assert "DENIED_CONTROL_FD" in output
        assert "DENIED_RUNNER_ENVIRON" in output
        assert "DENIED_RUNNER_FD" in output
        assert "CAN_SIGNAL_CONTROL" not in output
        assert "CANNOT_SIGNAL_CONTROL" in output
        assert "CANNOT_SIGNAL_CONTROL_TERM" in output
        assert "COMMAND_HAS_SOCKET_FD" not in output
        assert "HAS_WORKER_AUTH_TOKEN" not in output
        assert "HAS_PWA_AUTH_TOKEN" not in output
        assert "HAS_AGENT_KEY" not in output
        assert "HAS_WORKER_IPC_FD" not in output
        assert "HAS_CREDENTIALS_JSON" not in output
        assert "CREDENTIAL_PRESENT" in output
        assert "cred-out=[REDACTED]" in output
        assert "noauth=401" in output
        for secret in [
            TOKEN,
            CREDENTIAL_SECRET,
            PWA_SECRET,
            AGENT_SECRET,
        ]:
            assert secret not in output
        logs = _docker("logs", name, timeout=5)
        combined_logs = logs.stdout + logs.stderr
        for forbidden in [
            TOKEN,
            CREDENTIAL_SECRET,
            PWA_SECRET,
            AGENT_SECRET,
            "COMMAND_HAS_SOCKET_FD",
        ]:
            assert forbidden not in combined_logs
    finally:
        _docker("rm", "-f", name, timeout=20)
        _docker("rmi", "-f", image, timeout=60)
