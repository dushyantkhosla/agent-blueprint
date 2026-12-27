from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from conftest import AUTH_HEADERS, collect_ndjson, fresh_lease_env


def output_text(events: list[dict]) -> str:
    return "".join(event["data"] for event in events if event.get("type") == "output")


def terminal_events(events: list[dict]) -> list[dict]:
    return [event for event in events if event.get("type") in {"exit", "error"}]


def _pid_is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


async def _wait_for_pid_file(path, timeout: float = 5.0) -> int:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if path.exists():
            text = path.read_text().strip()
            if text:
                return int(text)
        await asyncio.sleep(0.02)
    raise AssertionError(f"pid file {path} was not written")


async def _wait_for_pid_dead(pid: int, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if not _pid_is_alive(pid):
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"process {pid} survived cleanup")


@pytest.mark.asyncio
async def test_normal_shell_exit_terminates_detached_and_double_forked_descendants(
    client: httpx.AsyncClient, tmp_path
):
    command = (
        "( setsid bash -c 'echo $$ > detached.pid; exec sleep 30' "
        ">/dev/null 2>&1 < /dev/null & ); "
        "( ( setsid bash -c 'echo $$ > double-forked.pid; exec sleep 30' "
        ">/dev/null 2>&1 < /dev/null & ) & ); sleep 0.15"
    )
    async with client.stream(
        "POST", "/exec", headers=AUTH_HEADERS, json={"command": command}
    ) as response:
        events, _ = await collect_ndjson(response)

    detached_pid = int((tmp_path / "detached.pid").read_text().strip())
    double_forked_pid = int((tmp_path / "double-forked.pid").read_text().strip())
    assert terminal_events(events) == [{"type": "exit", "exit_code": 0}]
    await _wait_for_pid_dead(detached_pid)
    await _wait_for_pid_dead(double_forked_pid)


@pytest.mark.asyncio
async def test_timeout_terminates_detached_descendant_before_terminal(
    client: httpx.AsyncClient, tmp_path
):
    command = (
        "( setsid bash -c 'echo $$ > timeout-detached.pid; exec sleep 30' "
        ">/dev/null 2>&1 < /dev/null & ); sleep 30"
    )
    async with client.stream(
        "POST",
        "/exec",
        headers=AUTH_HEADERS,
        json={"command": command, "timeout": 0.6},
    ) as response:
        events, _ = await collect_ndjson(response)

    detached_pid = int((tmp_path / "timeout-detached.pid").read_text().strip())
    assert terminal_events(events) == [
        {"type": "error", "code": "timeout", "message": "command timed out"}
    ]
    await _wait_for_pid_dead(detached_pid)


@pytest.mark.asyncio
async def test_output_limit_terminates_detached_descendant_before_terminal(tmp_path):
    from conftest import make_config, start_worker

    running = await start_worker(make_config(tmp_path, max_output_bytes=100))
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=10) as client:
            command = (
                "( setsid bash -c 'echo $$ > cap-detached.pid; exec sleep 30' "
                ">/dev/null 2>&1 < /dev/null & ); "
                "head -c 20000 /dev/zero | tr '\\0' x"
            )
            async with client.stream(
                "POST", "/exec", headers=AUTH_HEADERS, json={"command": command}
            ) as response:
                events, _ = await collect_ndjson(response)
    finally:
        await running.stop()

    detached_pid = int((tmp_path / "cap-detached.pid").read_text().strip())
    terminals = terminal_events(events)
    assert len(terminals) == 1
    assert terminals[0]["type"] == "error"
    assert terminals[0]["code"] == "output_limit"
    assert 0 < len(output_text(events).encode("utf-8")) <= 100
    await _wait_for_pid_dead(detached_pid)


@pytest.mark.asyncio
async def test_observed_disconnect_terminates_detached_descendant(
    client: httpx.AsyncClient, tmp_path
):
    command = (
        "( setsid bash -c 'echo $$ > disconnect-detached.pid; exec sleep 30' "
        ">/dev/null 2>&1 < /dev/null & ); sleep 30"
    )
    async with client.stream(
        "POST", "/exec", headers=AUTH_HEADERS, json={"command": command}
    ) as response:
        async for line in response.aiter_lines():
            if line and json.loads(line).get("type") == "started":
                break
        detached_pid = await _wait_for_pid_file(tmp_path / "disconnect-detached.pid")

    await _wait_for_pid_dead(detached_pid)


@pytest.mark.asyncio
async def test_shutdown_rejects_new_work_and_cleans_active_trees(tmp_path):
    from conftest import make_config, start_worker

    running = await start_worker(make_config(tmp_path, max_concurrency=1))
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=15) as client:
            command = (
                "( setsid bash -c 'echo $$ > shutdown-detached.pid; exec sleep 30' "
                ">/dev/null 2>&1 < /dev/null & ); sleep 30"
            )
            async with client.stream(
                "POST", "/exec", headers=AUTH_HEADERS, json={"command": command}
            ) as response:
                lines = response.aiter_lines()
                events = []
                async for line in lines:
                    if not line:
                        continue
                    event = json.loads(line)
                    events.append(event)
                    if event.get("type") == "started":
                        break

                detached_pid = await _wait_for_pid_file(
                    tmp_path / "shutdown-detached.pid"
                )
                stop_task = asyncio.create_task(running.stop())
                for _ in range(200):
                    if running.app.state.runtime.shutting_down:
                        break
                    await asyncio.sleep(0.01)
                assert running.app.state.runtime.shutting_down

                marker = tmp_path / "shutdown-rejected-marker"
                rejected = await client.post(
                    "/exec",
                    headers=AUTH_HEADERS,
                    json={"command": f"touch {marker.name}"},
                )
                assert rejected.status_code == 503
                assert rejected.json()["error"]["code"] == "shutting_down"
                assert not marker.exists()

                async for line in lines:
                    if line:
                        events.append(json.loads(line))
                await stop_task
    finally:
        if not running.task.done():
            await running.stop()

    assert events[0] == {"type": "started"}
    assert terminal_events(events) == [
        {"type": "error", "code": "shutdown", "message": "worker is shutting down"}
    ]
    await _wait_for_pid_dead(detached_pid)


def _read_cmdline(pid: int) -> str:
    try:
        raw = open(f"/proc/{pid}/cmdline", "rb").read()
    except OSError:
        return ""
    return raw.replace(b"\0", b" ").decode("utf-8", errors="replace")


def _find_supervisor_for_process(pid: int) -> int:
    current = pid
    for _ in range(20):
        try:
            stat = open(f"/proc/{current}/stat", "rb").read()
        except OSError:
            break
        close_index = stat.rfind(b")")
        fields = stat[close_index + 2 :].split()
        ppid = int(fields[1])
        if "skill_worker.supervisor" in _read_cmdline(current):
            return current
        if ppid <= 1:
            break
        current = ppid
    raise AssertionError(f"no supervisor ancestor found for pid {pid}")


async def _start_stream_task(client: httpx.AsyncClient, command: str):
    started = asyncio.Event()
    lines: list[str] = []

    async def consume(response: httpx.Response):
        async for line in response.aiter_lines():
            if not line:
                continue
            lines.append(line)
            if json.loads(line).get("type") == "started":
                started.set()

    async def run():
        async with client.stream(
            "POST", "/exec", headers=AUTH_HEADERS, json={"command": command}
        ) as response:
            assert response.status_code == 200
            await consume(response)

    task = asyncio.create_task(run())
    await asyncio.wait_for(started.wait(), timeout=5)
    return task, lines


@pytest.mark.asyncio
async def test_supervisor_failure_fences_concurrent_commands_and_verifies_cleanup(
    tmp_path,
):
    from conftest import make_config, start_worker

    running = await start_worker(
        make_config(
            tmp_path,
            max_concurrency=2,
            queue_timeout_seconds=0.2,
            terminate_grace_seconds=0.8,
            cleanup_verify_timeout_seconds=2.0,
        )
    )
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=15) as client:
            command_a = (
                "echo $$ > a-shell.pid; "
                "( setsid bash -c 'echo $$ > a-detached.pid; exec sleep 30' "
                ">/dev/null 2>&1 < /dev/null & ); sleep 30"
            )
            command_b = (
                "trap '' TERM; echo $$ > b-shell.pid; "
                "( setsid bash -c 'echo $$ > b-detached.pid; exec sleep 30' "
                ">/dev/null 2>&1 < /dev/null & ); sleep 30"
            )
            task_a, lines_a = await _start_stream_task(client, command_a)
            task_b, lines_b = await _start_stream_task(client, command_b)
            a_shell = await _wait_for_pid_file(tmp_path / "a-shell.pid")
            a_detached = await _wait_for_pid_file(tmp_path / "a-detached.pid")
            await _wait_for_pid_file(tmp_path / "b-shell.pid")
            b_detached = await _wait_for_pid_file(tmp_path / "b-detached.pid")

            supervisor_a = _find_supervisor_for_process(a_shell)
            os.kill(supervisor_a, 9)

            for _ in range(100):
                health = await client.get("/healthz")
                if health.status_code == 503:
                    break
                await asyncio.sleep(0.01)
            assert health.status_code == 503
            assert running.app.state.runtime.fenced

            marker = tmp_path / "fence-rejected-marker"
            rejected = await client.post(
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": f"touch {marker.name}"},
            )
            assert rejected.status_code == 503
            assert rejected.json()["error"]["code"] == "fenced"
            assert not marker.exists()

            await asyncio.wait_for(asyncio.gather(task_a, task_b), timeout=10)
            events_a = [json.loads(line) for line in lines_a]
            events_b = [json.loads(line) for line in lines_b]
            assert terminal_events(events_a) == [
                {
                    "type": "error",
                    "code": "cleanup_failed",
                    "message": "command supervisor failed; cleanup verified",
                }
            ]
            assert terminal_events(events_b)[0]["type"] == "error"
            assert terminal_events(events_b)[0]["code"] == "cleanup_failed"
            await _wait_for_pid_dead(a_detached)
            await _wait_for_pid_dead(b_detached)

            for _ in range(100):
                health = await client.get("/healthz")
                if health.status_code == 200:
                    break
                await asyncio.sleep(0.02)
            assert health.status_code == 200

            recovered_events = []
            async with client.stream(
                "POST",
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": "printf 'recovered\\n'"},
            ) as response:
                assert response.status_code == 200
                recovered_events, _ = await collect_ndjson(response)
            assert output_text(recovered_events) == "recovered\n"
            assert terminal_events(recovered_events) == [
                {"type": "exit", "exit_code": 0}
            ]
    finally:
        await running.stop()


@pytest.mark.asyncio
async def test_failed_cleanup_verification_fences_and_exits_for_restart(tmp_path):
    from conftest import make_config, start_worker

    running = await start_worker(
        make_config(
            tmp_path,
            terminate_grace_seconds=0.2,
            cleanup_verify_timeout_seconds=0.5,
            test_fail_cleanup_verification=True,
        )
    )
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=15) as client:
            command = "echo $$ > verify-shell.pid; sleep 30"
            async with client.stream(
                "POST", "/exec", headers=AUTH_HEADERS, json={"command": command}
            ) as response:
                events, _ = await collect_ndjson(response)
            shell_pid = int((tmp_path / "verify-shell.pid").read_text().strip())
            assert terminal_events(events) == [
                {
                    "type": "error",
                    "code": "cleanup_failed",
                    "message": "failed to verify command cleanup",
                }
            ]
            await _wait_for_pid_dead(shell_pid)

            for _ in range(100):
                if running.app.state.runtime.fatal_exit_code is not None:
                    break
                await asyncio.sleep(0.02)
            assert running.app.state.runtime.fatal_exit_code == 1
            assert running.app.state.runtime.fenced

            marker = tmp_path / "failed-verify-marker"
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
                assert rejected.json()["error"]["code"] == "fenced"
            assert not marker.exists()

            for _ in range(100):
                if running.task.done():
                    break
                await asyncio.sleep(0.02)
            assert running.task.done()
    finally:
        if not running.task.done():
            await running.stop()


@pytest.mark.asyncio
async def test_runner_death_fences_worker_and_interrupts_active_stream(tmp_path):
    from conftest import make_config, start_worker

    running = await start_worker(
        make_config(
            tmp_path,
            max_concurrency=1,
            terminate_grace_seconds=0.3,
            cleanup_verify_timeout_seconds=1.0,
        )
    )
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=15) as client:
            command = (
                "echo run >> runs.log; "
                "( setsid bash -c 'echo $$ > runner-death-detached.pid; "
                "exec sleep 30' >/dev/null 2>&1 < /dev/null & ); sleep 30"
            )
            events: list[dict] = []
            async with client.stream(
                "POST", "/exec", headers=AUTH_HEADERS, json={"command": command}
            ) as response:
                lines = response.aiter_lines()
                async for line in lines:
                    if not line:
                        continue
                    event = json.loads(line)
                    events.append(event)
                    if event.get("type") == "started":
                        break
                detached_pid = await _wait_for_pid_file(
                    tmp_path / "runner-death-detached.pid"
                )
                runtime = running.app.state.runtime
                runner_process = runtime._runner_process
                assert runner_process is not None
                os.kill(runner_process.pid, 9)
                async for line in lines:
                    if line:
                        events.append(json.loads(line))

            await _wait_for_pid_dead(detached_pid)
            assert events[0] == {"type": "started"}
            assert terminal_events(events) == []
            for _ in range(100):
                if running.app.state.runtime.fatal_exit_code is not None:
                    break
                await asyncio.sleep(0.02)
            assert running.app.state.runtime.fatal_exit_code == 1
            assert running.app.state.runtime.fenced

            marker = tmp_path / "runner-death-marker"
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
                assert rejected.json()["error"]["code"] in {
                    "fenced",
                    "shutting_down",
                }
            assert not marker.exists()
            for _ in range(100):
                if running.task.done():
                    break
                await asyncio.sleep(0.02)
            assert running.task.done()
    finally:
        if not running.task.done():
            await running.stop()
    assert (tmp_path / "runs.log").read_text().splitlines() == ["run"]


@pytest.mark.asyncio
async def test_control_server_loss_still_cleans_command_tree(tmp_path):
    import socket
    import subprocess
    import sys
    import time
    from pathlib import Path

    worker_dir = Path(__file__).resolve().parents[1]
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    (tmp_path / "home").mkdir()
    (tmp_path / "artifacts").mkdir()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(worker_dir / "src")
    env["WORKER_HOST"] = "127.0.0.1"
    env["WORKER_PORT"] = str(port)
    env["WORKER_AUTH_TOKEN"] = "server-loss-token"
    env["WORKER_WORKSPACE_ROOT"] = str(tmp_path)
    env["WORKER_HOME_DIR"] = str(tmp_path / "home")
    env["WORKER_TERMINATE_GRACE_SECONDS"] = "0.3"
    env["WORKER_CLEANUP_VERIFY_TIMEOUT_SECONDS"] = "1.0"
    env.update(fresh_lease_env(tmp_path))
    server_process = subprocess.Popen(
        [sys.executable, "-m", "skill_worker.server"],
        cwd=worker_dir,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 10
        ready = False
        while time.monotonic() < deadline:
            if server_process.poll() is not None:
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

        command = (
            "( setsid bash -c 'echo $$ > server-loss-detached.pid; "
            "exec sleep 30' >/dev/null 2>&1 < /dev/null & ); sleep 30"
        )
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10) as client:
            with client.stream(
                "POST",
                "/exec",
                headers={"Authorization": "Bearer server-loss-token"},
                json={"command": command},
            ) as response:
                assert response.status_code == 200
                for line in response.iter_lines():
                    if line and json.loads(line).get("type") == "started":
                        break
                deadline = time.monotonic() + 5
                pid_file = tmp_path / "server-loss-detached.pid"
                while time.monotonic() < deadline and not pid_file.exists():
                    time.sleep(0.02)
                assert pid_file.exists()
                detached_pid = int(pid_file.read_text().strip())
                server_process.kill()
                server_process.wait(timeout=5)
    finally:
        if server_process.poll() is None:
            server_process.kill()
            server_process.wait(timeout=5)

    await _wait_for_pid_dead(detached_pid, timeout=5.0)


@pytest.mark.asyncio
async def test_entrypoint_sigterm_cleans_active_tree_and_exits_cleanly(tmp_path):
    import signal
    import socket
    import subprocess
    import sys
    from pathlib import Path

    worker_dir = Path(__file__).resolve().parents[1]
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    (tmp_path / "home").mkdir()
    (tmp_path / "artifacts").mkdir()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(worker_dir / "src")
    env["WORKER_HOST"] = "127.0.0.1"
    env["WORKER_PORT"] = str(port)
    env["WORKER_AUTH_TOKEN"] = "sigterm-token"
    env["WORKER_WORKSPACE_ROOT"] = str(tmp_path)
    env["WORKER_HOME_DIR"] = str(tmp_path / "home")
    env["WORKER_TERMINATE_GRACE_SECONDS"] = "0.3"
    env["WORKER_CLEANUP_VERIFY_TIMEOUT_SECONDS"] = "1.0"
    env.update(fresh_lease_env(tmp_path))
    server_process = subprocess.Popen(
        [sys.executable, "-m", "skill_worker.server"],
        cwd=worker_dir,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        ready = False
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}", timeout=10
        ) as client:
            for _ in range(200):
                if server_process.poll() is not None:
                    break
                try:
                    health = await client.get("/healthz")
                    if health.status_code == 200:
                        ready = True
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.05)
            assert ready

            command = (
                "( setsid bash -c 'echo $$ > sigterm-detached.pid; "
                "exec sleep 30' >/dev/null 2>&1 < /dev/null & ); sleep 30"
            )
            events = []
            async with client.stream(
                "POST",
                "/exec",
                headers={"Authorization": "Bearer sigterm-token"},
                json={"command": command},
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
                detached_pid = await _wait_for_pid_file(
                    tmp_path / "sigterm-detached.pid"
                )
                server_process.send_signal(signal.SIGTERM)
                async for line in lines:
                    if line:
                        events.append(json.loads(line))
            await _wait_for_pid_dead(detached_pid)
            for _ in range(200):
                if server_process.poll() is not None:
                    break
                await asyncio.sleep(0.02)
            assert server_process.poll() in (0, -signal.SIGTERM)
    finally:
        if server_process.poll() is None:
            server_process.kill()
            server_process.wait(timeout=5)

    assert terminal_events(events) == [
        {"type": "error", "code": "shutdown", "message": "worker is shutting down"}
    ]


@pytest.mark.parametrize(
    "reason,expected_code,expected_message",
    [
        ("shutdown", "shutting_down", "worker is shutting down"),
        ("fence", "fenced", "worker is fenced"),
    ],
)
def test_supervisor_does_not_spawn_after_buffered_cancel(
    tmp_path, reason, expected_code, expected_message
):
    marker = tmp_path / f"{reason}-must-not-run"
    request = {
        "command": f"touch '{marker}'",
        "cwd": str(tmp_path),
        "env": {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8"},
        "timeout_seconds": 5.0,
        "max_output_bytes": 1024,
        "grace_seconds": 0.2,
        "verify_timeout_seconds": 1.0,
    }
    stdin = (
        json.dumps(request, separators=(",", ":"))
        + "\n"
        + json.dumps({"type": "cancel", "reason": reason}, separators=(",", ":"))
        + "\n"
    )
    worker_dir = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(worker_dir / "src")
    result = subprocess.run(
        [sys.executable, "-m", "skill_worker.supervisor"],
        cwd=worker_dir,
        env=env,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    events = [json.loads(line) for line in result.stdout.splitlines() if line]
    assert all(event.get("type") != "started" for event in events)
    assert terminal_events(events) == [
        {
            "type": "error",
            "code": expected_code,
            "message": expected_message,
        }
    ]
    assert not marker.exists()


@pytest.mark.asyncio
async def test_entrypoint_sigterm_bounded_with_stalled_http_response(tmp_path):
    import signal
    import socket
    import subprocess
    import sys
    from pathlib import Path

    import httpx

    worker_dir = Path(__file__).resolve().parents[1]
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    (tmp_path / "home").mkdir()
    (tmp_path / "artifacts").mkdir()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(worker_dir / "src")
    env["WORKER_HOST"] = "127.0.0.1"
    env["WORKER_PORT"] = str(port)
    env["WORKER_AUTH_TOKEN"] = "stalled-shutdown-token"
    env["WORKER_WORKSPACE_ROOT"] = str(tmp_path)
    env["WORKER_HOME_DIR"] = str(tmp_path / "home")
    env["WORKER_TERMINATE_GRACE_SECONDS"] = "0.2"
    env["WORKER_CLEANUP_VERIFY_TIMEOUT_SECONDS"] = "1.0"
    env["WORKER_MAX_OUTPUT_BYTES"] = str(16 * 1024 * 1024)
    env.update(fresh_lease_env(tmp_path))
    server_process = subprocess.Popen(
        [sys.executable, "-m", "skill_worker.server"],
        cwd=worker_dir,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    stalled_sock = None
    try:
        ready = False
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}", timeout=5
        ) as client:
            for _ in range(200):
                if server_process.poll() is not None:
                    break
                try:
                    health = await client.get("/healthz")
                    if health.status_code == 200:
                        ready = True
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.05)
            assert ready

        loop = asyncio.get_running_loop()
        stalled_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        stalled_sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        stalled_sock.setblocking(False)
        await loop.sock_connect(stalled_sock, ("127.0.0.1", port))
        command = (
            "echo $$ > shutdown-stall-shell.pid; "
            "( setsid bash -c 'echo $$ > shutdown-stall-detached.pid; exec sleep 30' "
            ">/dev/null 2>&1 < /dev/null & ); "
            "head -c 8000000 /dev/zero | tr '\\0' a; "
            "touch shutdown-stall-output-done; sleep 30"
        )
        payload = json.dumps({"command": command}).encode("utf-8")
        request = (
            b"POST /exec HTTP/1.1\r\n"
            + f"Host: 127.0.0.1:{port}\r\n".encode("ascii")
            + b"Authorization: Bearer stalled-shutdown-token\r\n"
            + b"Content-Type: application/json\r\n"
            + f"Content-Length: {len(payload)}\r\n".encode("ascii")
            + b"Connection: close\r\n\r\n"
            + payload
        )
        await loop.sock_sendall(stalled_sock, request)
        shell_pid = await _wait_for_pid_file(tmp_path / "shutdown-stall-shell.pid")
        detached_pid = await _wait_for_pid_file(
            tmp_path / "shutdown-stall-detached.pid"
        )
        output_done = tmp_path / "shutdown-stall-output-done"
        deadline = loop.time() + 5
        while loop.time() < deadline and not output_done.exists():
            await asyncio.sleep(0.02)
        assert output_done.exists()
        await asyncio.sleep(0.2)

        server_process.send_signal(signal.SIGTERM)
        exit_deadline = loop.time() + 6
        while loop.time() < exit_deadline and server_process.poll() is None:
            await asyncio.sleep(0.05)
        assert server_process.poll() is not None, (
            "worker server blocked on stalled HTTP response during shutdown"
        )
        await _wait_for_pid_dead(shell_pid)
        await _wait_for_pid_dead(detached_pid)
    finally:
        if stalled_sock is not None:
            stalled_sock.close()
        if server_process.poll() is None:
            server_process.kill()
            server_process.wait(timeout=5)


@pytest.mark.asyncio
async def test_fatal_shutdown_bounded_with_stalled_http_response(tmp_path):
    import socket
    from urllib.parse import urlsplit

    from conftest import AUTH_HEADERS, make_config, start_worker

    running = await start_worker(
        make_config(
            tmp_path,
            max_concurrency=1,
            max_output_bytes=8 * 1024 * 1024,
            terminate_grace_seconds=0.2,
            cleanup_verify_timeout_seconds=1.0,
        )
    )
    stalled_sock = None
    try:
        parsed = urlsplit(running.url)
        port = parsed.port or 80
        loop = asyncio.get_running_loop()
        stalled_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        stalled_sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        stalled_sock.setblocking(False)
        await loop.sock_connect(stalled_sock, ("127.0.0.1", port))
        command = (
            "echo $$ > fatal-stall-shell.pid; "
            "( setsid bash -c 'echo $$ > fatal-stall-detached.pid; exec sleep 30' "
            ">/dev/null 2>&1 < /dev/null & ); "
            "head -c 4000000 /dev/zero | tr '\\0' a; "
            "touch fatal-stall-output-done; sleep 30"
        )
        payload = json.dumps({"command": command}).encode("utf-8")
        request = (
            b"POST /exec HTTP/1.1\r\n"
            + f"Host: 127.0.0.1:{port}\r\n".encode("ascii")
            + f"Authorization: {AUTH_HEADERS['Authorization']}\r\n".encode("ascii")
            + b"Content-Type: application/json\r\n"
            + f"Content-Length: {len(payload)}\r\n".encode("ascii")
            + b"Connection: close\r\n\r\n"
            + payload
        )
        await loop.sock_sendall(stalled_sock, request)
        shell_pid = await _wait_for_pid_file(tmp_path / "fatal-stall-shell.pid")
        detached_pid = await _wait_for_pid_file(tmp_path / "fatal-stall-detached.pid")
        output_done = tmp_path / "fatal-stall-output-done"
        deadline = loop.time() + 5
        while loop.time() < deadline and not output_done.exists():
            await asyncio.sleep(0.02)
        assert output_done.exists()
        await asyncio.sleep(0.2)

        running.app.state.runtime._trigger_fatal(1)
        await asyncio.wait_for(running.task, timeout=6)
        await _wait_for_pid_dead(shell_pid)
        await _wait_for_pid_dead(detached_pid)
    finally:
        if stalled_sock is not None:
            stalled_sock.close()
        if not running.task.done():
            await running.stop()


@pytest.mark.asyncio
async def test_entrypoint_sigterm_ignoring_command_gets_terminal_shutdown(tmp_path):
    import signal
    import socket
    import subprocess
    import sys
    from pathlib import Path

    import httpx

    worker_dir = Path(__file__).resolve().parents[1]
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    (tmp_path / "home").mkdir()
    (tmp_path / "artifacts").mkdir()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(worker_dir / "src")
    env["WORKER_HOST"] = "127.0.0.1"
    env["WORKER_PORT"] = str(port)
    env["WORKER_AUTH_TOKEN"] = "sigterm-ignore-token"
    env["WORKER_WORKSPACE_ROOT"] = str(tmp_path)
    env["WORKER_HOME_DIR"] = str(tmp_path / "home")
    # Grace is longer than the old 2s graceful HTTP timeout; the server must
    # use its runtime cleanup budget and still deliver the terminal event.
    env["WORKER_TERMINATE_GRACE_SECONDS"] = "2.5"
    env["WORKER_CLEANUP_VERIFY_TIMEOUT_SECONDS"] = "1.0"
    env.update(fresh_lease_env(tmp_path))
    server_process = subprocess.Popen(
        [sys.executable, "-m", "skill_worker.server"],
        cwd=worker_dir,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        ready = False
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}", timeout=10
        ) as client:
            for _ in range(200):
                if server_process.poll() is not None:
                    break
                try:
                    health = await client.get("/healthz")
                    if health.status_code == 200:
                        ready = True
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.05)
            assert ready

            command = (
                "trap '' TERM; echo $$ > sigterm-ignore.pid; "
                "while :; do sleep 0.2; done"
            )
            events = []
            async with client.stream(
                "POST",
                "/exec",
                headers={"Authorization": "Bearer sigterm-ignore-token"},
                json={"command": command},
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
                pid = await _wait_for_pid_file(tmp_path / "sigterm-ignore.pid")
                server_process.send_signal(signal.SIGTERM)

                async def read_remaining():
                    async for line in lines:
                        if line:
                            events.append(json.loads(line))

                await asyncio.wait_for(read_remaining(), timeout=7)
            await _wait_for_pid_dead(pid)
            deadline = asyncio.get_running_loop().time() + 7
            while (
                asyncio.get_running_loop().time() < deadline
                and server_process.poll() is None
            ):
                await asyncio.sleep(0.05)
            assert server_process.poll() is not None
    finally:
        if server_process.poll() is None:
            server_process.kill()
            server_process.wait(timeout=5)

    assert events[0] == {"type": "started"}
    assert terminal_events(events) == [
        {"type": "error", "code": "shutdown", "message": "worker is shutting down"}
    ]
