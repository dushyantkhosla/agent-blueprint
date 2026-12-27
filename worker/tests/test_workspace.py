from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import httpx
import pytest

from conftest import (
    AUTH_HEADERS,
    TOKEN,
    collect_ndjson,
    make_config,
    start_worker,
    fresh_lease_env,
)

WORKER_DIR = Path(__file__).resolve().parents[1]


def output_text(events: list[dict]) -> str:
    return "".join(event["data"] for event in events if event.get("type") == "output")


def terminal_events(events: list[dict]) -> list[dict]:
    return [event for event in events if event.get("type") in {"exit", "error"}]


@pytest.mark.asyncio
async def test_workspace_exchange_staging_bin_and_shared_artifacts(tmp_path):
    (tmp_path / "bin").mkdir(exist_ok=True)
    tool = tmp_path / "bin" / "worker-bin-tool"
    tool.write_text("#!/bin/sh\nprintf 'bin-tool:%s\\n' \"$1\"\n")
    tool.chmod(0o755)
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir(exist_ok=True)
    (artifacts / "staged-input.txt").write_text("input from host\n")

    running = await start_worker(make_config(tmp_path))
    try:
        command = (
            "worker-bin-tool staged; "
            "cat artifacts/staged-input.txt; "
            "printf 'deliverable-from-worker\\n' > artifacts/output.txt; "
            "pwd"
        )
        async with httpx.AsyncClient(base_url=running.url, timeout=10) as client:
            async with client.stream(
                "POST",
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": command},
            ) as response:
                assert response.status_code == 200
                events, _ = await collect_ndjson(response)
    finally:
        await running.stop()

    assert events[0] == {"type": "started"}
    assert terminal_events(events) == [{"type": "exit", "exit_code": 0}]
    lines = output_text(events).splitlines()
    assert lines[0] == "bin-tool:staged"
    assert lines[1] == "input from host"
    assert lines[2] == str(tmp_path.resolve())
    assert (artifacts / "output.txt").read_text() == "deliverable-from-worker\n"
    assert not list(tmp_path.glob(".skill-worker-write-*"))
    assert not list(artifacts.glob(".skill-worker-write-*"))
    assert not list((tmp_path / "home").glob(".skill-worker-write-*"))


@pytest.mark.asyncio
@pytest.mark.parametrize("unwritable", ["scratch", "home", "artifacts"])
async def test_unwritable_workspace_path_reports_unhealthy_and_rejects_commands(
    tmp_path, unwritable
):
    if unwritable == "scratch":
        scratch_bad = tmp_path / "scratch-is-a-file"
        scratch_bad.write_text("not a directory")
        home = tmp_path / "home"
        home.mkdir(exist_ok=True)
        config = make_config(
            tmp_path, workspace_root=scratch_bad, home_dir=home
        )
        marker = scratch_bad
    else:
        config = make_config(tmp_path)
        marker = tmp_path / "rejected-marker"
        target = tmp_path / unwritable
        if target.is_dir():
            target.rmdir()
        target.write_text("not a writable directory")

    running = await start_worker(config)
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=10) as client:
            health = await client.get("/healthz")
            rejected = await client.post(
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": f"touch '{marker}'"},
            )
            assert not running.task.done()
    finally:
        await running.stop()

    assert health.status_code == 503
    assert health.json() == {"status": "not_ready"}
    assert TOKEN not in health.text
    assert rejected.status_code == 503
    payload = rejected.json()
    assert payload["error"]["code"] == "not_ready"
    assert TOKEN not in rejected.text
    if unwritable == "scratch":
        assert marker.read_text() == "not a directory"
    else:
        assert not marker.exists()


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def test_bootstrap_stays_up_unhealthy_when_artifacts_are_unwritable(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    artifacts = tmp_path / "artifacts"
    artifacts.write_text("not a directory")
    port = _free_port()
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PYTHONPATH": str(WORKER_DIR / "src"),
        "WORKER_AUTH_TOKEN": TOKEN,
        "WORKER_WORKSPACE_ROOT": str(tmp_path),
        "WORKER_HOME_DIR": str(home),
        "WORKER_HOST": "127.0.0.1",
        "WORKER_PORT": str(port),
        "WORKER_BOOTSTRAP_TEST_SAME_UID": "1",
        **fresh_lease_env(tmp_path),
    }
    process = subprocess.Popen(
        [sys.executable, "-m", "skill_worker.bootstrap"],
        cwd=WORKER_DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 10
        health_status: int | None = None
        while time.monotonic() < deadline:
            if process.poll() is not None:
                break
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/healthz", timeout=0.5
                ) as response:
                    health_status = response.status
            except urllib.error.HTTPError as exc:
                health_status = exc.code
            except (urllib.error.URLError, OSError):
                time.sleep(0.05)
                continue
            break
        assert health_status == 503
        assert process.poll() is None
        rejected = httpx.post(
            f"http://127.0.0.1:{port}/exec",
            headers=AUTH_HEADERS,
            json={"command": "true"},
            timeout=2,
        )
        assert rejected.status_code == 503
        assert rejected.json()["error"]["code"] == "not_ready"
    finally:
        process.terminate()
        try:
            _stdout, stderr = process.communicate(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            _stdout, stderr = process.communicate(timeout=8)

    assert TOKEN not in stderr
    assert "artifacts" in stderr
