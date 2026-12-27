from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from conftest import AUTH_HEADERS, TOKEN, collect_ndjson, make_config, start_worker
from skill_worker.lease import write_lease

WORKER_DIR = Path(__file__).resolve().parents[1]


def _terminal_events(events: list[dict]) -> list[dict]:
    return [event for event in events if event.get("type") in {"exit", "error"}]


def _pid_is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


async def _wait_for_pid_dead(pid: int, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if not _pid_is_alive(pid):
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"process {pid} survived lease fence")


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _server_env(tmp_path: Path, port: int, lease_path: Path, **extra: str) -> dict[str, str]:
    (tmp_path / "home").mkdir(exist_ok=True)
    (tmp_path / "artifacts").mkdir(exist_ok=True)
    env = os.environ.copy()
    env["PYTHONPATH"] = str(WORKER_DIR / "src")
    env["WORKER_HOST"] = "127.0.0.1"
    env["WORKER_PORT"] = str(port)
    env["WORKER_AUTH_TOKEN"] = TOKEN
    env["WORKER_WORKSPACE_ROOT"] = str(tmp_path)
    env["WORKER_HOME_DIR"] = str(tmp_path / "home")
    env["WORKER_FIREWALL_LEASE_PATH"] = str(lease_path)
    env["WORKER_FIREWALL_LEASE_MAX_AGE_SECONDS"] = "2"
    env["WORKER_FIREWALL_LEASE_CHECK_INTERVAL_SECONDS"] = "0.05"
    env["WORKER_FIREWALL_STARTUP_TIMEOUT_SECONDS"] = "5"
    env.update(extra)
    return env


@pytest.mark.asyncio
async def test_fresh_lease_allows_health_and_commands(tmp_path):
    lease = tmp_path / "lease" / "lease.json"
    lease.parent.mkdir()
    write_lease(lease, sequence=1)
    running = await start_worker(
        make_config(
            tmp_path,
            firewall_lease_path=lease,
            firewall_lease_max_age_seconds=5.0,
            firewall_lease_check_interval_seconds=0.05,
            firewall_startup_timeout_seconds=2.0,
        )
    )
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=10) as client:
            health = await client.get("/healthz")
            async with client.stream(
                "POST",
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": "printf 'lease-ok\\n'"},
            ) as response:
                assert response.status_code == 200
                events, _ = await collect_ndjson(response)
    finally:
        await running.stop()

    assert health.status_code == 200
    assert events[0] == {"type": "started"}
    assert "".join(
        event["data"] for event in events if event.get("type") == "output"
    ) == "lease-ok\n"
    assert _terminal_events(events) == [{"type": "exit", "exit_code": 0}]


@pytest.mark.asyncio
async def test_stale_lease_blocks_health_and_every_command_without_monitor_tick(
    tmp_path,
):
    lease = tmp_path / "lease" / "lease.json"
    lease.parent.mkdir()
    write_lease(lease, sequence=1)
    running = await start_worker(
        make_config(
            tmp_path,
            firewall_lease_path=lease,
            firewall_lease_max_age_seconds=0.3,
            firewall_lease_check_interval_seconds=100.0,
            firewall_startup_timeout_seconds=2.0,
        )
    )
    try:
        await asyncio.sleep(0.45)
        async with httpx.AsyncClient(base_url=running.url, timeout=10) as client:
            health = await client.get("/healthz")
            marker = tmp_path / "must-not-start"
            rejected = await client.post(
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": f"touch {marker.name}"},
            )
        assert health.status_code == 503
        assert health.json() == {"status": "not_ready"}
        assert rejected.status_code == 503
        assert rejected.json()["error"]["code"] == "fenced"
        assert not marker.exists()
        for _ in range(200):
            if (
                running.task.done()
                and running.app.state.runtime.fatal_exit_code is not None
            ):
                break
            await asyncio.sleep(0.02)
        assert running.app.state.runtime.fenced
        assert running.app.state.runtime.fatal_exit_code == 1
        assert running.task.done()
    finally:
        if not running.task.done():
            await running.stop()


@pytest.mark.asyncio
async def test_lease_loss_fences_active_commands_and_kills_detached_tree(tmp_path):
    lease = tmp_path / "lease" / "lease.json"
    lease.parent.mkdir()
    write_lease(lease, sequence=1)
    running = await start_worker(
        make_config(
            tmp_path,
            firewall_lease_path=lease,
            firewall_lease_max_age_seconds=1.0,
            firewall_lease_check_interval_seconds=0.05,
            firewall_startup_timeout_seconds=2.0,
            max_concurrency=1,
            terminate_grace_seconds=0.3,
            cleanup_verify_timeout_seconds=1.0,
        )
    )
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=15) as client:
            command = (
                "echo $$ > lease-shell.pid; "
                "( setsid bash -c 'echo $$ > lease-detached.pid; "
                "while :; do echo tick >> lease-ticks.log; sleep 0.05; done' "
                ">/dev/null 2>&1 < /dev/null & ); sleep 30"
            )
            events: list[dict] = []
            async with client.stream(
                "POST", "/exec", headers=AUTH_HEADERS, json={"command": command}
            ) as response:
                assert response.status_code == 200
                lines = response.aiter_lines()
                async for line in lines:
                    if not line:
                        continue
                    event = json.loads(line)
                    events.append(event)
                    if event.get("type") == "started":
                        break
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and not (
                    tmp_path / "lease-detached.pid"
                ).exists():
                    await asyncio.sleep(0.02)
                shell_pid = int((tmp_path / "lease-shell.pid").read_text().strip())
                detached_pid = int(
                    (tmp_path / "lease-detached.pid").read_text().strip()
                )
                lease.unlink()
                async for line in lines:
                    if line:
                        events.append(json.loads(line))

            await _wait_for_pid_dead(shell_pid)
            await _wait_for_pid_dead(detached_pid)
            assert events[0] == {"type": "started"}
            terminals = _terminal_events(events)
            assert len(terminals) == 1
            assert terminals[0]["type"] == "error"
            assert terminals[0]["code"] in {"cleanup_failed", "shutdown"}

            for _ in range(200):
                if (
                    running.app.state.runtime.fatal_exit_code is not None
                    and running.task.done()
                ):
                    break
                await asyncio.sleep(0.02)
            assert running.app.state.runtime.fenced
            assert running.app.state.runtime.fatal_exit_code == 1
            assert running.task.done()

            marker = tmp_path / "after-fence-marker"
            try:
                rejected = await client.post(
                    "/exec",
                    headers=AUTH_HEADERS,
                    json={"command": f"touch {marker.name}"},
                )
            except httpx.HTTPError:
                rejected = None
            if rejected is not None:
                assert rejected.status_code == 503
                assert rejected.json()["error"]["code"] in {"fenced", "shutting_down"}
            assert not marker.exists()
    finally:
        if not running.task.done():
            await running.stop()


@pytest.mark.asyncio
async def test_lease_loss_stays_fenced_until_fresh_lease_from_restarted_firewall_before_exit(
    tmp_path,
):
    lease = tmp_path / "lease" / "lease.json"
    lease.parent.mkdir()
    write_lease(lease, sequence=4, now=time.time())
    running = await start_worker(
        make_config(
            tmp_path,
            firewall_lease_path=lease,
            firewall_lease_max_age_seconds=1.0,
            firewall_lease_check_interval_seconds=0.05,
            firewall_startup_timeout_seconds=3.0,
            terminate_grace_seconds=0.2,
            cleanup_verify_timeout_seconds=1.0,
        )
    )
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=10) as client:
            assert (await client.get("/healthz")).status_code == 200
            lease.unlink()
            for _ in range(100):
                if running.app.state.runtime.fenced:
                    break
                await asyncio.sleep(0.02)
            assert running.app.state.runtime.fenced
            # The worker must remain alive (fenced, not restarted) until the
            # restarted firewall publishes a fresh lease. It must not reopen
            # commands in the old network namespace while waiting.
            await asyncio.sleep(0.4)
            assert running.app.state.runtime.fatal_exit_code is None
            assert not running.task.done()
            assert (await client.get("/healthz")).status_code == 503
            marker = tmp_path / "must-not-run-before-restart"
            rejected = await client.post(
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": f"touch {marker.name}"},
            )
            assert rejected.status_code == 503
            assert rejected.json()["error"]["code"] == "fenced"
            assert not marker.exists()

            # A new firewall incarnation publishes a fresh sequence/timestamp.
            write_lease(lease, sequence=1, now=time.time())
            for _ in range(200):
                if (
                    running.app.state.runtime.fatal_exit_code is not None
                    and running.task.done()
                ):
                    break
                await asyncio.sleep(0.02)
            assert running.app.state.runtime.fenced
            assert running.app.state.runtime.fatal_exit_code == 1
            assert running.task.done()
            assert not marker.exists()
    finally:
        if not running.task.done():
            await running.stop()


@pytest.mark.asyncio
async def test_refreshed_same_lease_stays_healthy_but_firewall_counter_restart_fences(
    tmp_path,
):
    lease = tmp_path / "lease" / "lease.json"
    lease.parent.mkdir()
    write_lease(lease, sequence=5, now=time.time())
    running = await start_worker(
        make_config(
            tmp_path,
            firewall_lease_path=lease,
            firewall_lease_max_age_seconds=5.0,
            firewall_lease_check_interval_seconds=100.0,
            firewall_startup_timeout_seconds=2.0,
        )
    )
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=10) as client:
            assert (await client.get("/healthz")).status_code == 200
            assert (await client.get("/healthz")).status_code == 200
            write_lease(lease, sequence=6, now=time.time())
            assert (await client.get("/healthz")).status_code == 200
            # A restarted firewall starts its counter at 1 with a new timestamp.
            write_lease(lease, sequence=1, now=time.time())
            health = await client.get("/healthz")
            assert health.status_code == 503
            for _ in range(200):
                if (
                    running.app.state.runtime.fatal_exit_code is not None
                    and running.task.done()
                ):
                    break
                await asyncio.sleep(0.02)
            assert running.app.state.runtime.fenced
            assert running.app.state.runtime.fatal_exit_code == 1
            assert running.task.done()
    finally:
        if not running.task.done():
            await running.stop()


def test_entrypoint_waits_for_fresh_lease_before_listening_then_becomes_ready(
    tmp_path,
):
    port = _free_port()
    lease = tmp_path / "lease" / "lease.json"
    lease.parent.mkdir()
    env = _server_env(tmp_path, port, lease)
    process = subprocess.Popen(
        [sys.executable, "-m", "skill_worker.server"],
        cwd=WORKER_DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        time.sleep(0.4)
        assert process.poll() is None
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe.settimeout(0.5)
        try:
            with pytest.raises(OSError):
                probe.connect(("127.0.0.1", port))
        finally:
            probe.close()

        write_lease(lease, sequence=1)
        deadline = time.monotonic() + 8
        health = None
        while time.monotonic() < deadline:
            if process.poll() is not None:
                break
            try:
                health = httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=0.5)
                if health.status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.05)
        assert health is not None and health.status_code == 200
        assert TOKEN not in health.text
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def test_entrypoint_exits_nonzero_when_lease_never_appears(tmp_path):
    port = _free_port()
    lease = tmp_path / "missing-lease.json"
    env = _server_env(
        tmp_path,
        port,
        lease,
        WORKER_FIREWALL_STARTUP_TIMEOUT_SECONDS="0.3",
    )
    result = subprocess.run(
        [sys.executable, "-m", "skill_worker.server"],
        cwd=WORKER_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode != 0
    assert "lease" in result.stderr.lower()
    assert TOKEN not in result.stderr
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.settimeout(0.3)
    try:
        with pytest.raises(OSError):
            probe.connect(("127.0.0.1", port))
    finally:
        probe.close()


def test_entrypoint_exits_nonzero_after_lease_loss(tmp_path):
    port = _free_port()
    lease = tmp_path / "lease" / "lease.json"
    lease.parent.mkdir()
    write_lease(lease, sequence=1)
    env = _server_env(
        tmp_path,
        port,
        lease,
        WORKER_FIREWALL_LEASE_MAX_AGE_SECONDS="0.4",
        WORKER_FIREWALL_LEASE_CHECK_INTERVAL_SECONDS="0.05",
        WORKER_TERMINATE_GRACE_SECONDS="0.2",
        WORKER_CLEANUP_VERIFY_TIMEOUT_SECONDS="1.0",
    )
    process = subprocess.Popen(
        [sys.executable, "-m", "skill_worker.server"],
        cwd=WORKER_DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 8
        ready = False
        while time.monotonic() < deadline:
            if process.poll() is not None:
                break
            try:
                health = httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=0.5)
                if health.status_code == 200:
                    ready = True
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.05)
        assert ready
        lease.unlink()
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and process.poll() is None:
            time.sleep(0.05)
        assert process.poll() is not None
        assert process.returncode != 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        stdout, stderr = process.communicate(timeout=2) if process.poll() is not None else ("", "")
    assert TOKEN not in stdout + stderr
