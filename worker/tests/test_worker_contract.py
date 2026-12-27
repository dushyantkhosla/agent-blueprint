from __future__ import annotations

import asyncio
import json
import os
import socket
import time
from contextlib import suppress
from urllib.parse import urlsplit

import httpx
import pytest

from conftest import AUTH_HEADERS, TOKEN, collect_ndjson, run_worker_entrypoint, fresh_lease_env


@pytest.mark.asyncio
async def test_healthz_is_ready_without_leaking_configuration(client: httpx.AsyncClient):
    response = await client.get("/healthz")

    assert response.status_code == 200
    assert TOKEN not in response.text
    assert "worker-test-secret" not in response.text


@pytest.mark.asyncio
async def test_missing_bearer_token_is_rejected_before_execution(
    client: httpx.AsyncClient, tmp_path
):
    marker = tmp_path / "should-not-exist"
    response = await client.post(
        "/exec",
        json={"command": f"touch {marker.name}"},
    )

    assert response.status_code == 401
    payload = response.json()
    assert payload["error"]["code"] == "unauthorized"
    assert isinstance(payload["error"]["message"], str) and payload["error"]["message"]
    assert not marker.exists()
    assert TOKEN not in response.text


@pytest.mark.asyncio
async def test_wrong_bearer_token_is_rejected_without_exposing_secrets(
    client: httpx.AsyncClient, tmp_path
):
    marker = tmp_path / "wrong-token-marker"
    response = await client.post(
        "/exec",
        headers={"Authorization": "Bearer definitely-not-the-token"},
        json={"command": f"touch {marker.name}"},
    )

    assert response.status_code == 401
    payload = response.json()
    assert payload["error"]["code"] == "unauthorized"
    assert not marker.exists()
    assert TOKEN not in response.text


@pytest.mark.asyncio
async def test_malformed_authorization_header_is_rejected(
    client: httpx.AsyncClient, tmp_path
):
    marker = tmp_path / "malformed-auth-marker"
    response = await client.post(
        "/exec",
        headers={"Authorization": f"Basic {TOKEN}"},
        json={"command": f"touch {marker.name}"},
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert not marker.exists()


@pytest.mark.asyncio
async def test_valid_bearer_auth_is_accepted(client: httpx.AsyncClient):
    async with client.stream(
        "POST",
        "/exec",
        headers=AUTH_HEADERS,
        json={"command": "true"},
    ) as response:
        assert response.status_code == 200


@pytest.mark.parametrize("token_value", [None, "", "   "])
def test_missing_or_empty_worker_token_refuses_to_start_and_listen(
    token_value: str | None,
):
    returncode, stdout, stderr = run_worker_entrypoint(
        {"WORKER_AUTH_TOKEN": token_value}
    )

    assert returncode != 0
    assert stdout == ""
    assert "WORKER_AUTH_TOKEN" in stderr


def test_worker_entrypoint_does_not_listen_when_token_is_missing():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    returncode, _, _ = run_worker_entrypoint(
        {"WORKER_AUTH_TOKEN": "", "WORKER_PORT": str(port)}
    )
    assert returncode != 0
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.settimeout(0.5)
    try:
        with pytest.raises(OSError):
            probe.connect(("127.0.0.1", port))
    finally:
        probe.close()



@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {"command": ""},
        {"command": "   \x00"},
        {"command": 123},
        {"command": None},
        {"command": "a" * (32 * 1024 + 1)},
        {"command": "true", "env": {"SECRET": "x"}},
        {"command": "true", "extra": "value"},
        [],
        "true",
        None,
    ],
)
async def test_invalid_request_shapes_are_rejected_before_spawn(
    client: httpx.AsyncClient, tmp_path, body
):
    marker = tmp_path / "invalid-request-marker"
    if marker.exists():
        marker.unlink()
    if isinstance(body, dict):
        payload = {"command": f"touch {marker.name}", **body}
        response = await client.post("/exec", headers=AUTH_HEADERS, json=payload)
    else:
        response = await client.post(
            "/exec",
            headers={**AUTH_HEADERS, "Content-Type": "application/json"},
            content=__import__("json").dumps(body).encode(),
        )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"
    assert not marker.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw_body",
    [
        b"{",
        b"",
        b"\xff\xfe",
        b'{"command":"true"} trailing',
        b'{"command":"true","timeout":NaN}',
        b'{"command":"true","timeout":Infinity}',
    ],
)
async def test_malformed_json_is_rejected_before_spawn(
    client: httpx.AsyncClient, raw_body: bytes
):
    response = await client.post(
        "/exec",
        headers={**AUTH_HEADERS, "Content-Type": "application/json"},
        content=raw_body,
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


@pytest.mark.asyncio
async def test_oversized_body_is_rejected_before_spawn(client: httpx.AsyncClient):
    body = b'{"command":"true","padding":"' + b"x" * (64 * 1024) + b'"}'
    response = await client.post(
        "/exec",
        headers={**AUTH_HEADERS, "Content-Type": "application/json"},
        content=body,
    )

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "request_too_large"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cwd_value",
    [
        123,
        None,
        "a" * 4097,
        "bad\x00path",
        "/etc",
        "../",
        "does-not-exist",
        "file.txt",
        "/tmp/definitely-outside-workspace",
    ],
)
async def test_invalid_cwd_is_rejected_before_spawn(
    client: httpx.AsyncClient, tmp_path, cwd_value
):
    (tmp_path / "file.txt").write_text("not a directory")
    marker = tmp_path / "invalid-cwd-marker"
    response = await client.post(
        "/exec",
        headers=AUTH_HEADERS,
        json={"command": f"touch {marker.name}", "cwd": cwd_value},
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_cwd"
    assert not marker.exists()


@pytest.mark.asyncio
async def test_cwd_symlink_escape_is_rejected_before_spawn(
    client: httpx.AsyncClient, tmp_path
):
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir(exist_ok=True)
    escape = tmp_path / "escape-link"
    escape.symlink_to(outside, target_is_directory=True)
    marker = tmp_path / "symlink-escape-marker"
    response = await client.post(
        "/exec",
        headers=AUTH_HEADERS,
        json={"command": f"touch {marker.name}", "cwd": "escape-link"},
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_cwd"
    assert not marker.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "timeout_value",
    [
        0,
        -1,
        -0.5,
        10.001,
        10**400,
        "5",
        True,
        None,
        [1],
    ],
)
async def test_invalid_timeout_is_rejected_before_spawn(
    client: httpx.AsyncClient, tmp_path, timeout_value
):
    marker = tmp_path / "invalid-timeout-marker"
    response = await client.post(
        "/exec",
        headers=AUTH_HEADERS,
        json={"command": f"touch {marker.name}", "timeout": timeout_value},
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_timeout"
    assert not marker.exists()


@pytest.mark.asyncio
async def test_exec_accepts_valid_request_without_unknown_fields(
    client: httpx.AsyncClient,
):
    async with client.stream(
        "POST",
        "/exec",
        headers=AUTH_HEADERS,
        json={"command": "true", "cwd": ".", "timeout": 5},
    ) as response:
        assert response.status_code == 200


@pytest.mark.asyncio
async def test_healthz_reports_not_ready_without_details(tmp_path):
    from conftest import make_config, start_worker

    running = await start_worker(make_config(tmp_path), health_check=lambda: False)
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=5) as client:
            response = await client.get("/healthz")
    finally:
        await running.stop()

    assert response.status_code == 503
    assert response.json() == {"status": "not_ready"}
    assert TOKEN not in response.text


@pytest.mark.asyncio
async def test_fenced_worker_rejects_new_work_and_is_not_healthy(
    worker, client: httpx.AsyncClient, tmp_path
):
    worker.app.state.runtime.fenced = True
    marker = tmp_path / "fenced-marker"
    response = await client.post(
        "/exec",
        headers=AUTH_HEADERS,
        json={"command": f"touch {marker.name}"},
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "fenced"
    assert not marker.exists()
    assert (await client.get("/healthz")).status_code == 503


@pytest.mark.asyncio
async def test_shutting_down_worker_rejects_new_work_and_is_not_healthy(
    worker, client: httpx.AsyncClient, tmp_path
):
    worker.app.state.runtime.shutting_down = True
    marker = tmp_path / "shutdown-marker"
    response = await client.post(
        "/exec",
        headers=AUTH_HEADERS,
        json={"command": f"touch {marker.name}"},
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "shutting_down"
    assert not marker.exists()
    assert (await client.get("/healthz")).status_code == 503


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["fenced", "shutting_down"])
async def test_runner_pre_start_rejection_is_a_not_started_http_error_not_ndjson(
    worker, client: httpx.AsyncClient, tmp_path, code
):
    async def reject_before_start(_exec_request, control=None):
        yield {"type": "error", "code": code, "message": code}

    worker.app.state.runtime.runner.execute = reject_before_start
    response = await client.post(
        "/exec",
        headers=AUTH_HEADERS,
        json={"command": "touch runner-race-marker"},
    )

    assert response.status_code == 503
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["error"]["code"] == code
    assert not (tmp_path / "runner-race-marker").exists()


def test_worker_entrypoint_listens_authenticates_and_stops_with_valid_config(tmp_path):
    import os
    import subprocess
    import sys
    import time
    from pathlib import Path

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    worker_dir = Path(__file__).resolve().parents[1]
    (tmp_path / "home").mkdir()
    (tmp_path / "artifacts").mkdir()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(worker_dir / "src")
    env["WORKER_HOST"] = "127.0.0.1"
    env["WORKER_PORT"] = str(port)
    env["WORKER_AUTH_TOKEN"] = TOKEN
    env["WORKER_WORKSPACE_ROOT"] = str(tmp_path)
    env["WORKER_HOME_DIR"] = str(tmp_path / "home")
    env.update(fresh_lease_env(tmp_path))
    process = subprocess.Popen(
        [sys.executable, "-m", "skill_worker.server"],
        cwd=worker_dir,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 10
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
        unauthorized = httpx.post(
            f"http://127.0.0.1:{port}/exec",
            json={"command": "true"},
            timeout=2,
        )
        assert unauthorized.status_code == 401
        assert TOKEN not in unauthorized.text
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def _make_exec_request(body: dict, *, disconnect: bool = False) -> object:
    from starlette.requests import Request

    sent = False
    never = asyncio.Event()

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {
                "type": "http.request",
                "body": json.dumps(body).encode("utf-8"),
                "more_body": False,
            }
        if disconnect:
            return {"type": "http.disconnect"}
        await never.wait()

    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/exec",
            "root_path": "",
            "scheme": "http",
            "query_string": b"",
            "headers": [
                (b"authorization", AUTH_HEADERS["Authorization"].encode("utf-8")),
                (b"content-type", b"application/json"),
            ],
            "client": ("127.0.0.1", 1234),
            "server": ("127.0.0.1", 80),
            "http_version": "1.1",
        },
        receive,
    )


def _exec_endpoint(app):
    route = next(
        route
        for route in app.routes
        if getattr(route, "path", None) == "/exec"
        and getattr(route, "methods", None)
        and "POST" in route.methods
    )
    return route.endpoint


@pytest.mark.asyncio
async def test_prefetch_cancellation_closes_iterator_and_releases_slot(tmp_path):
    from conftest import make_config, start_worker

    running = await start_worker(
        make_config(tmp_path, max_concurrency=1, queue_timeout_seconds=0)
    )
    try:
        entered = asyncio.Event()
        closed = asyncio.Event()

        async def blocked(_request, control=None):
            entered.set()
            try:
                await asyncio.Event().wait()
                yield {"type": "error", "code": "fenced", "message": "fenced"}
            finally:
                closed.set()

        running.app.state.runtime.runner.execute = blocked
        endpoint = _exec_endpoint(running.app)
        task = asyncio.create_task(endpoint(_make_exec_request({"command": "true"})))
        await asyncio.wait_for(entered.wait(), timeout=2)
        task.cancel()
        with suppress(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)
        await asyncio.wait_for(closed.wait(), timeout=2)

        async def reject(_request, control=None):
            yield {"type": "error", "code": "fenced", "message": "fenced"}

        running.app.state.runtime.runner.execute = reject
        response = await endpoint(_make_exec_request({"command": "true"}))
        assert response.status_code == 503
        assert json.loads(response.body)["error"]["code"] == "fenced"
    finally:
        await running.stop()


@pytest.mark.asyncio
async def test_prefetch_rejection_closes_iterator_and_releases_slot(tmp_path):
    from conftest import make_config, start_worker

    running = await start_worker(
        make_config(tmp_path, max_concurrency=1, queue_timeout_seconds=0)
    )
    try:
        closed = asyncio.Event()

        async def reject(_request, control=None):
            try:
                yield {"type": "error", "code": "fenced", "message": "fenced"}
            finally:
                closed.set()

        running.app.state.runtime.runner.execute = reject
        endpoint = _exec_endpoint(running.app)
        response = await endpoint(_make_exec_request({"command": "true"}))
        assert response.status_code == 503
        assert json.loads(response.body)["error"]["code"] == "fenced"
        await asyncio.wait_for(closed.wait(), timeout=2)

        response = await endpoint(_make_exec_request({"command": "true"}))
        assert response.status_code == 503
        assert json.loads(response.body)["error"]["code"] == "fenced"
    finally:
        await running.stop()


@pytest.mark.asyncio
async def test_prefetch_error_closes_iterator_and_releases_slot(tmp_path):
    from conftest import make_config, start_worker

    running = await start_worker(
        make_config(tmp_path, max_concurrency=1, queue_timeout_seconds=0)
    )
    try:
        closed = asyncio.Event()

        async def broken(_request, control=None):
            try:
                raise RuntimeError("prefetch failed")
                yield
            finally:
                closed.set()

        running.app.state.runtime.runner.execute = broken
        endpoint = _exec_endpoint(running.app)
        response = await endpoint(_make_exec_request({"command": "true"}))
        assert response.status_code == 200
        sent = []

        never = asyncio.Event()

        async def receive():
            await never.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)

        await response(
            {"type": "http", "method": "POST", "path": "/exec"},
            receive,
            send,
        )
        body = b"".join(
            message.get("body", b"")
            for message in sent
            if message.get("type") == "http.response.body"
        )
        events = [json.loads(line) for line in body.splitlines() if line]
        assert events == [
            {
                "type": "error",
                "code": "internal_error",
                "message": "internal worker error",
            }
        ]
        await asyncio.wait_for(closed.wait(), timeout=2)

        async def reject(_request, control=None):
            yield {"type": "error", "code": "fenced", "message": "fenced"}

        running.app.state.runtime.runner.execute = reject
        second = await endpoint(_make_exec_request({"command": "true"}))
        assert second.status_code == 503
        assert json.loads(second.body)["error"]["code"] == "fenced"
    finally:
        await running.stop()


@pytest.mark.asyncio
async def test_execute_failure_during_prefetch_releases_slot(tmp_path):
    from conftest import make_config, start_worker

    running = await start_worker(
        make_config(tmp_path, max_concurrency=1, queue_timeout_seconds=0)
    )
    try:
        def broken(_request, control=None):
            raise RuntimeError("execute failed")

        running.app.state.runtime.runner.execute = broken
        endpoint = _exec_endpoint(running.app)
        with pytest.raises(RuntimeError):
            await endpoint(_make_exec_request({"command": "true"}))

        async def reject(_request, control=None):
            yield {"type": "error", "code": "fenced", "message": "fenced"}

        running.app.state.runtime.runner.execute = reject
        response = await endpoint(_make_exec_request({"command": "true"}))
        assert response.status_code == 503
        assert json.loads(response.body)["error"]["code"] == "fenced"
    finally:
        await running.stop()


def _pid_is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


async def _wait_for_pid_file(path, timeout: float = 3.0) -> int:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if path.exists():
            text = path.read_text().strip()
            if text:
                return int(text)
        await asyncio.sleep(0.02)
    raise AssertionError(f"pid file {path} was not written")


async def _wait_for_pid_dead(pid: int, timeout: float = 3.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if not _pid_is_alive(pid):
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"process {pid} survived")


def _raw_exec_request(port: int, body: dict) -> bytes:
    payload = json.dumps(body).encode("utf-8")
    return (
        b"POST /exec HTTP/1.1\r\n"
        + f"Host: 127.0.0.1:{port}\r\n".encode("ascii")
        + f"Authorization: {AUTH_HEADERS['Authorization']}\r\n".encode("ascii")
        + b"Content-Type: application/json\r\n"
        + f"Content-Length: {len(payload)}\r\n".encode("ascii")
        + b"Connection: close\r\n\r\n"
        + payload
    )


@pytest.mark.asyncio
async def test_real_tcp_disconnect_during_delayed_prefetch_releases_slot_without_start(
    tmp_path,
):
    from conftest import make_config, start_worker

    running = await start_worker(
        make_config(tmp_path, max_concurrency=1, queue_timeout_seconds=0)
    )
    release = asyncio.Event()
    try:
        entered = asyncio.Event()
        closed = asyncio.Event()
        marker = tmp_path / "disconnect-delayed-marker"

        async def delayed(_request, control=None):
            entered.set()
            try:
                await release.wait()
                marker.write_text("started")
                yield {"type": "started"}
                yield {"type": "exit", "exit_code": 0}
            finally:
                closed.set()

        running.app.state.runtime.runner.execute = delayed
        parsed = urlsplit(running.url)
        port = parsed.port or 80
        loop = asyncio.get_running_loop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setblocking(False)
        await loop.sock_connect(sock, (parsed.hostname or "127.0.0.1", port))
        await loop.sock_sendall(sock, _raw_exec_request(port, {"command": "true"}))
        await asyncio.wait_for(entered.wait(), timeout=3)
        sock.close()
        await asyncio.wait_for(closed.wait(), timeout=2)
        assert not marker.exists()

        async def reject(_request, control=None):
            yield {"type": "error", "code": "fenced", "message": "fenced"}

        running.app.state.runtime.runner.execute = reject
        async with httpx.AsyncClient(base_url=running.url, timeout=5) as client:
            second = await client.post(
                "/exec", headers=AUTH_HEADERS, json={"command": "true"}
            )
        assert second.status_code == 503
        assert second.json()["error"]["code"] == "fenced"
        assert not marker.exists()
    finally:
        release.set()
        await running.stop()


@pytest.mark.asyncio
async def test_stalled_http_reader_enforces_redacted_output_limit_and_frees_slot(
    tmp_path,
):
    from conftest import make_config, start_worker

    cap = 256 * 1024
    running = await start_worker(
        make_config(
            tmp_path,
            max_concurrency=1,
            queue_timeout_seconds=0,
            max_output_bytes=cap,
            default_timeout_seconds=10.0,
            max_timeout_seconds=20.0,
            terminate_grace_seconds=0.2,
            cleanup_verify_timeout_seconds=1.0,
        )
    )
    sock = None
    try:
        parsed = urlsplit(running.url)
        port = parsed.port or 80
        loop = asyncio.get_running_loop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        sock.setblocking(False)
        await loop.sock_connect(sock, (parsed.hostname or "127.0.0.1", port))
        pid_path = tmp_path / "stalled-volume.pid"
        command = f"echo $$ > {pid_path}; yes X"
        await loop.sock_sendall(sock, _raw_exec_request(port, {"command": command}))
        pid = await _wait_for_pid_file(pid_path)
        # The HTTP reader has not consumed the response; output limit must
        # still terminate the command and release the slot independently.
        await _wait_for_pid_dead(pid, timeout=5)

        deadline = asyncio.get_running_loop().time() + 5
        async with httpx.AsyncClient(base_url=running.url, timeout=5) as client:
            while True:
                async with client.stream(
                    "POST",
                    "/exec",
                    headers=AUTH_HEADERS,
                    json={"command": "printf 'next\n'"},
                ) as second:
                    if second.status_code == 503:
                        body = await second.aread()
                        if json.loads(body)["error"]["code"] == "busy":
                            assert asyncio.get_running_loop().time() < deadline
                            await asyncio.sleep(0.05)
                            continue
                        raise AssertionError(body)
                    assert second.status_code == 200
                    events, _ = await collect_ndjson(second)
                    break
        assert "".join(
            event["data"] for event in events if event.get("type") == "output"
        ) == "next\n"
        assert [event for event in events if event.get("type") in {"exit", "error"}] == [
            {"type": "exit", "exit_code": 0}
        ]
    finally:
        if sock is not None:
            sock.close()
        await running.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["shutdown", "cleanup_failed"])
async def test_post_spawn_cancel_terminal_without_started_is_not_http_503(
    tmp_path, code
):
    from conftest import make_config, start_worker

    running = await start_worker(
        make_config(tmp_path, max_concurrency=1, queue_timeout_seconds=0)
    )
    try:
        async def cancel_after_delivery(_request, control=None):
            yield {"type": "error", "code": code, "message": "cancelled"}

        running.app.state.runtime.runner.execute = cancel_after_delivery
        async with httpx.AsyncClient(base_url=running.url, timeout=5) as client:
            async with client.stream(
                "POST",
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": "true"},
            ) as response:
                assert response.status_code == 200
                assert response.headers["content-type"].startswith(
                    "application/x-ndjson"
                )
                events, _ = await collect_ndjson(response)
        assert events == [
            {"type": "error", "code": code, "message": "cancelled"}
        ]
    finally:
        await running.stop()


@pytest.mark.asyncio
async def test_stalled_response_holds_slot_until_drained_or_closed(tmp_path):
    from conftest import make_config, start_worker

    running = await start_worker(
        make_config(tmp_path, max_concurrency=1, queue_timeout_seconds=0)
    )
    allow_send = asyncio.Event()
    response_task = None
    try:
        async def emit(_request, control=None):
            yield {"type": "started"}
            yield {"type": "output", "data": "x" * 4096}
            yield {"type": "exit", "exit_code": 0}

        running.app.state.runtime.runner.execute = emit
        endpoint = _exec_endpoint(running.app)
        response = await endpoint(_make_exec_request({"command": "true"}))
        assert response.status_code == 200
        send_blocked = asyncio.Event()
        sent = []

        async def receive():
            await asyncio.Event().wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message.get("type") == "http.response.body":
                send_blocked.set()
                await allow_send.wait()
            sent.append(message)

        response_task = asyncio.create_task(
            response({"type": "http", "method": "POST", "path": "/exec"}, receive, send)
        )
        await asyncio.wait_for(send_blocked.wait(), timeout=2)

        async def reject(_request, control=None):
            yield {"type": "error", "code": "fenced", "message": "fenced"}

        running.app.state.runtime.runner.execute = reject
        busy = await endpoint(_make_exec_request({"command": "true"}))
        assert busy.status_code == 503
        assert json.loads(busy.body)["error"]["code"] == "busy"

        allow_send.set()
        await asyncio.wait_for(response_task, timeout=2)
        response_task = None

        freed = await endpoint(_make_exec_request({"command": "true"}))
        assert freed.status_code == 503
        assert json.loads(freed.body)["error"]["code"] == "fenced"

        # Closing/canceling a second stalled response also releases its slot.
        running.app.state.runtime.runner.execute = emit
        response = await endpoint(_make_exec_request({"command": "true"}))
        send_blocked = asyncio.Event()

        async def blocking_send(message):
            if message.get("type") == "http.response.body":
                send_blocked.set()
                await asyncio.Event().wait()
            sent.append(message)

        response_task = asyncio.create_task(
            response(
                {"type": "http", "method": "POST", "path": "/exec"},
                receive,
                blocking_send,
            )
        )
        await asyncio.wait_for(send_blocked.wait(), timeout=2)
        still_busy = await endpoint(_make_exec_request({"command": "true"}))
        assert still_busy.status_code == 503
        assert json.loads(still_busy.body)["error"]["code"] == "busy"
        response_task.cancel()
        with suppress(asyncio.CancelledError):
            await response_task
        response_task = None
        running.app.state.runtime.runner.execute = reject
        freed_after_close = await endpoint(_make_exec_request({"command": "true"}))
        assert freed_after_close.status_code == 503
        assert json.loads(freed_after_close.body)["error"]["code"] == "fenced"
    finally:
        allow_send.set()
        if response_task is not None and not response_task.done():
            response_task.cancel()
            with suppress(asyncio.CancelledError):
                await response_task
        await running.stop()


@pytest.mark.asyncio
async def test_mid_body_client_disconnect_is_clean_and_never_executes(tmp_path):
    from conftest import make_config, start_worker

    running = await start_worker(
        make_config(tmp_path, max_concurrency=1, queue_timeout_seconds=0)
    )
    sock = None
    try:
        executed = asyncio.Event()

        async def record(_request, control=None):
            executed.set()
            yield {"type": "started"}
            yield {"type": "exit", "exit_code": 0}

        running.app.state.runtime.runner.execute = record
        parsed = urlsplit(running.url)
        port = parsed.port or 80
        loop = asyncio.get_running_loop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setblocking(False)
        await loop.sock_connect(sock, (parsed.hostname or "127.0.0.1", port))
        partial = (
            b"POST /exec HTTP/1.1\r\n"
            + f"Host: 127.0.0.1:{port}\r\n".encode("ascii")
            + f"Authorization: {AUTH_HEADERS['Authorization']}\r\n".encode("ascii")
            + b"Content-Type: application/json\r\n"
            + b"Content-Length: 100\r\n\r\n"
            + b'{"command":'
        )
        await loop.sock_sendall(sock, partial)
        sock.close()
        sock = None
        await asyncio.sleep(0.3)
        assert not executed.is_set()

        async with httpx.AsyncClient(base_url=running.url, timeout=5) as client:
            health = await client.get("/healthz")
            assert health.status_code == 200

            async def reject(_request, control=None):
                yield {"type": "error", "code": "fenced", "message": "fenced"}

            running.app.state.runtime.runner.execute = reject
            second = await client.post(
                "/exec", headers=AUTH_HEADERS, json={"command": "true"}
            )
        assert second.status_code == 503
        assert second.json()["error"]["code"] == "fenced"
        assert not executed.is_set()
    finally:
        if sock is not None:
            sock.close()
        await running.stop()


@pytest.mark.asyncio
async def test_command_response_pump_append_output_tiny_chunks_is_linear(tmp_path):
    from conftest import make_config
    from skill_worker.ipc import CommandControl
    from skill_worker.server import CommandResponsePump, SlotLease

    lease = SlotLease(asyncio.Semaphore(1))
    pump = CommandResponsePump(
        make_config(tmp_path),
        events=None,
        first_event=None,
        prefetch_error=True,
        control=CommandControl(),
        lease=lease,
    )
    started = time.perf_counter()
    for _ in range(200_000):
        pump._append_output("x")
    elapsed = time.perf_counter() - started
    assert elapsed < 1.0, f"tiny-chunk append took {elapsed:.3f}s"

    pump._finish()
    lines = [line async for line in pump.stream()]
    text = "".join(
        json.loads(line)["data"]
        for line in lines
        if json.loads(line).get("type") == "output"
    )
    assert text == "x" * 200_000


@pytest.mark.asyncio
async def test_stalled_reader_after_command_finishes_releases_slot_bounded(tmp_path):
    from conftest import make_config, start_worker

    running = await start_worker(
        make_config(
            tmp_path,
            max_concurrency=1,
            queue_timeout_seconds=0,
            max_output_bytes=8 * 1024 * 1024,
            response_send_timeout_seconds=0.25,
            default_timeout_seconds=10.0,
            max_timeout_seconds=20.0,
            terminate_grace_seconds=0.2,
            cleanup_verify_timeout_seconds=1.0,
        )
    )
    sock = None
    try:
        parsed = urlsplit(running.url)
        port = parsed.port or 80
        loop = asyncio.get_running_loop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        sock.setblocking(False)
        await loop.sock_connect(sock, (parsed.hostname or "127.0.0.1", port))
        finished = tmp_path / "stalled-response-finished"
        command = (
            "head -c 4000000 /dev/zero | tr '\\0' a; "
            f"touch {finished.name}"
        )
        await loop.sock_sendall(sock, _raw_exec_request(port, {"command": command}))
        deadline = loop.time() + 5
        while loop.time() < deadline and not finished.exists():
            await asyncio.sleep(0.02)
        assert finished.exists()

        # The command has finished, but the reader is stalled. The bounded
        # send timeout must still release the slot and buffer promptly.
        freed = False
        deadline = loop.time() + 4
        async with httpx.AsyncClient(base_url=running.url, timeout=5) as client:
            while loop.time() < deadline:
                async with client.stream(
                    "POST",
                    "/exec",
                    headers=AUTH_HEADERS,
                    json={"command": "printf 'next\\n'"},
                ) as second:
                    if second.status_code == 200:
                        events, _ = await collect_ndjson(second)
                        freed = True
                        break
                    body = await second.aread()
                    assert json.loads(body)["error"]["code"] == "busy"
                await asyncio.sleep(0.05)
        assert freed
        assert "".join(
            event["data"] for event in events if event.get("type") == "output"
        ) == "next\n"
        assert [event for event in events if event.get("type") in {"exit", "error"}] == [
            {"type": "exit", "exit_code": 0}
        ]
    finally:
        if sock is not None:
            sock.close()
        await running.stop()


@pytest.mark.asyncio
async def test_send_guard_retrieves_completed_send_exception_on_cancellation():
    import gc

    from skill_worker.server import CommandStreamingResponse, SlotLease

    async def empty_content():
        if False:
            yield b""

    lease = SlotLease(asyncio.Semaphore(1))
    response = CommandStreamingResponse(
        empty_content(),
        lease,
        stop_event=asyncio.Event(),
    )
    loop = asyncio.get_running_loop()
    errors = []
    previous_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: errors.append(context))
    outer_task = None

    async def failing_send(_message):
        loop.call_soon(outer_task.cancel)
        raise RuntimeError("send failed")

    try:
        outer_task = asyncio.create_task(
            response._send_with_bounds(failing_send, {"type": "http.response.body"})
        )
        with suppress(asyncio.CancelledError, RuntimeError):
            await outer_task
        outer_task = None
        gc.collect()
        await asyncio.sleep(0.05)
    finally:
        loop.set_exception_handler(previous_handler)
    assert not any(
        "never retrieved" in str(context.get("message", ""))
        for context in errors
    )


def _decode_chunked_body(data: bytes) -> bytes:
    output = bytearray()
    position = 0
    while True:
        end = data.find(b"\r\n", position)
        assert end != -1, "incomplete chunk header"
        size = int(data[position:end].split(b";", 1)[0], 16)
        position = end + 2
        if size == 0:
            return bytes(output)
        output.extend(data[position : position + size])
        position += size
        assert data[position : position + 2] == b"\r\n", "invalid chunk"
        position += 2


@pytest.mark.asyncio
async def test_slow_progressing_reader_pausing_over_one_second_completes(tmp_path):
    from conftest import make_config, start_worker

    running = await start_worker(
        make_config(
            tmp_path,
            max_concurrency=1,
            max_output_bytes=8 * 1024 * 1024,
            default_timeout_seconds=10.0,
            max_timeout_seconds=20.0,
            terminate_grace_seconds=0.2,
            cleanup_verify_timeout_seconds=1.0,
        )
    )
    sock = None
    try:
        parsed = urlsplit(running.url)
        port = parsed.port or 80
        loop = asyncio.get_running_loop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        sock.setblocking(False)
        await loop.sock_connect(sock, (parsed.hostname or "127.0.0.1", port))
        await loop.sock_sendall(
            sock,
            _raw_exec_request(
                port,
                {"command": "head -c 4000000 /dev/zero | tr '\\0' a"},
            ),
        )
        received = bytearray()
        deadline = loop.time() + 5
        while b"\r\n\r\n" not in received and loop.time() < deadline:
            chunk = await asyncio.wait_for(loop.sock_recv(sock, 4096), timeout=2)
            if not chunk:
                break
            received.extend(chunk)
        assert b"\r\n\r\n" in received
        await asyncio.sleep(1.5)

        async def drain():
            while True:
                chunk = await loop.sock_recv(sock, 65536)
                if not chunk:
                    return
                received.extend(chunk)

        await asyncio.wait_for(drain(), timeout=10)
        header, raw_body = bytes(received).split(b"\r\n\r\n", 1)
        assert header.startswith(b"HTTP/1.1 200")
        if b"transfer-encoding: chunked" in header.lower():
            body = _decode_chunked_body(raw_body)
        else:
            body = raw_body
        events = [json.loads(line) for line in body.splitlines() if line]
        assert events[0] == {"type": "started"}
        output = "".join(
            event["data"] for event in events if event.get("type") == "output"
        )
        assert len(output) == 4_000_000
        assert output[:1024] == "a" * 1024
        assert [event for event in events if event.get("type") in {"exit", "error"}] == [
            {"type": "exit", "exit_code": 0}
        ]
    finally:
        if sock is not None:
            sock.close()
        await running.stop()
