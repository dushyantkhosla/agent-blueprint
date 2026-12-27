from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest_asyncio
import uvicorn
from fastapi import FastAPI

from skill_worker.config import RunnerConfig, WorkerConfig
from skill_worker.lease import write_lease
from skill_worker.server import create_app, runtime_shutdown_budget

TOKEN = "worker-test-secret-token"

AUTH_HEADERS = {"Authorization": f"Bearer {TOKEN}"}


@dataclass
class RunningWorker:
    url: str
    app: FastAPI
    config: WorkerConfig
    server: uvicorn.Server
    task: asyncio.Task[None]

    async def stop(self) -> None:
        runtime = self.app.state.runtime
        if not self.task.done():
            try:
                await asyncio.wait_for(runtime.begin_shutdown(), timeout=10)
            except (asyncio.TimeoutError, Exception):
                pass
            self.server.should_exit = True
        try:
            await asyncio.wait_for(self.task, timeout=5)
        except asyncio.TimeoutError:
            self.server.force_exit = True
            await asyncio.wait_for(self.task, timeout=5)
        except asyncio.CancelledError:
            pass


async def start_worker(
    config: WorkerConfig,
    *,
    health_check: Callable[[], bool] | None = None,
    credentials: dict[str, str] | None = None,
    runner_config: RunnerConfig | None = None,
) -> RunningWorker:
    if runner_config is None:
        runner_config = RunnerConfig(
            workspace_root=config.workspace_root,
            home_dir=config.home_dir,
            max_output_bytes=config.max_output_bytes,
            heartbeat_seconds=config.heartbeat_seconds,
            terminate_grace_seconds=config.terminate_grace_seconds,
            cleanup_verify_timeout_seconds=config.cleanup_verify_timeout_seconds,
            test_fail_cleanup_verification=config.test_fail_cleanup_verification,
            tz=config.tz,
            credentials=credentials or {},
        )
    holder: dict[str, uvicorn.Server] = {}

    def on_fatal(_code: int) -> None:
        server = holder.get("server")
        if server is not None and not server.should_exit:
            server.should_exit = True

    app = create_app(
        config,
        health_check=health_check,
        runner_config=runner_config,
        on_fatal=on_fatal,
    )
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    sock.setblocking(False)
    port = sock.getsockname()[1]
    uv_config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
        lifespan="on",
        timeout_graceful_shutdown=runtime_shutdown_budget(runner_config),
    )
    server = uvicorn.Server(uv_config)
    holder["server"] = server
    task = asyncio.create_task(server.serve(sockets=[sock]))
    while not server.started:
        if task.done():
            sock.close()
            await task
        await asyncio.sleep(0.01)
    return RunningWorker(
        url=f"http://127.0.0.1:{port}",
        app=app,
        config=config,
        server=server,
        task=task,
    )


def write_test_lease(directory: Path) -> Path:
    lease_dir = directory / "firewall-lease"
    lease_dir.mkdir(exist_ok=True)
    lease_dir.chmod(0o755)
    lease = lease_dir / "lease.json"
    write_lease(lease, sequence=1)
    lease.chmod(0o644)
    return lease


def fresh_lease_env(directory: Path) -> dict[str, str]:
    lease = write_test_lease(directory)
    return {
        "WORKER_FIREWALL_LEASE_PATH": str(lease),
        "WORKER_FIREWALL_LEASE_MAX_AGE_SECONDS": "3600",
        "WORKER_FIREWALL_STARTUP_TIMEOUT_SECONDS": "2",
    }


def make_config(tmp_path: Path, **overrides: Any) -> WorkerConfig:
    workspace_root = Path(overrides.get("workspace_root", tmp_path))
    home_dir = Path(overrides.get("home_dir", tmp_path / "home"))
    if workspace_root.is_dir():
        (workspace_root / "artifacts").mkdir(exist_ok=True)
    if workspace_root == tmp_path:
        home_dir.mkdir(exist_ok=True)
    defaults: dict[str, Any] = {
        "auth_token": TOKEN,
        "workspace_root": workspace_root,
        "home_dir": home_dir,
        "default_timeout_seconds": 5.0,
        "max_timeout_seconds": 10.0,
        "max_concurrency": 1,
        "queue_timeout_seconds": 0.2,
        "max_output_bytes": 1024 * 1024,
        "heartbeat_seconds": 10.0,
        "terminate_grace_seconds": 0.2,
        "cleanup_verify_timeout_seconds": 5.0,
        "host": "127.0.0.1",
        "port": 0,
        "tz": "UTC",
    }
    defaults.update(overrides)
    return WorkerConfig(**defaults)


@pytest_asyncio.fixture
async def worker(tmp_path: Path):
    cfg = make_config(tmp_path)
    running = await start_worker(cfg)
    try:
        yield running
    finally:
        await running.stop()


@pytest_asyncio.fixture
async def client(worker: RunningWorker):
    async with httpx.AsyncClient(base_url=worker.url, timeout=10) as http:
        yield http


async def collect_ndjson(response: httpx.Response) -> tuple[list[dict[str, Any]], list[bytes]]:
    raw_lines: list[bytes] = []
    events: list[dict[str, Any]] = []
    pending = b""
    async for chunk in response.aiter_raw():
        pending += chunk
        while b"\n" in pending:
            line, pending = pending.split(b"\n", 1)
            raw_lines.append(line + b"\n")
            events.append(json.loads(line.decode("utf-8")))
    assert pending == b"", f"unterminated NDJSON line: {pending!r}"
    return events, raw_lines


def run_worker_entrypoint(env_overrides: dict[str, str | None]) -> tuple[int, str, str]:
    worker_dir = Path(__file__).resolve().parents[1]
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(worker_dir / "src")
    env["WORKER_HOST"] = "127.0.0.1"
    env["WORKER_PORT"] = str(port)
    env.pop("WORKER_AUTH_TOKEN", None)
    for key, value in env_overrides.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    import subprocess

    result = subprocess.run(
        [sys.executable, "-m", "skill_worker.server"],
        cwd=worker_dir,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    return result.returncode, result.stdout, result.stderr
