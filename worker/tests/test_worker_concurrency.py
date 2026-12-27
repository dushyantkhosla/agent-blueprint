from __future__ import annotations

import asyncio
import os
import time

import httpx
import pytest

from conftest import (
    AUTH_HEADERS,
    collect_ndjson,
    make_config,
    start_worker,
)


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


@pytest.mark.asyncio
async def test_busy_returns_definitely_not_started_after_queue_timeout(tmp_path):
    running = await start_worker(
        make_config(tmp_path, max_concurrency=1, queue_timeout_seconds=0.2)
    )
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=10) as client:
            async with client.stream(
                "POST",
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": "printf 'A-start\\n'; sleep 0.5; printf 'A-end\\n'"},
            ) as first:
                first_lines = first.aiter_lines()
                first_events = []
                async for line in first_lines:
                    if not line:
                        continue
                    import json

                    event = json.loads(line)
                    first_events.append(event)
                    if event.get("type") == "started":
                        break

                marker = tmp_path / "busy-marker"
                request_started = time.monotonic()
                second = await client.post(
                    "/exec",
                    headers=AUTH_HEADERS,
                    json={"command": f"touch {marker.name}"},
                )
                waited = time.monotonic() - request_started
                assert second.status_code == 503
                assert second.json()["error"]["code"] == "busy"
                assert waited >= 0.15
                assert not marker.exists()

                remaining_lines = [line async for line in first_lines]
                for line in remaining_lines:
                    if line:
                        import json

                        first_events.append(json.loads(line))
                assert output_text(first_events) == "A-start\nA-end\n"
                assert terminal_events(first_events) == [
                    {"type": "exit", "exit_code": 0}
                ]
    finally:
        await running.stop()


@pytest.mark.asyncio
async def test_request_waits_for_slot_and_runs_after_release(tmp_path):
    running = await start_worker(
        make_config(tmp_path, max_concurrency=1, queue_timeout_seconds=1.0)
    )
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=10) as client:
            first_started = tmp_path / "first.started"

            async def run_first():
                async with client.stream(
                    "POST",
                    "/exec",
                    headers=AUTH_HEADERS,
                    json={
                        "command": (
                            f"touch {first_started.name}; sleep 0.35; printf 'A\\n'"
                        )
                    },
                ) as response:
                    assert response.status_code == 200
                    events, _ = await collect_ndjson(response)
                    return events

            first_task = asyncio.create_task(run_first())
            for _ in range(100):
                if first_started.exists():
                    break
                await asyncio.sleep(0.01)
            assert first_started.exists()

            request_started = time.monotonic()
            async with client.stream(
                "POST",
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": "printf 'B\\n'"},
            ) as second:
                assert second.status_code == 200
                second_events, _ = await collect_ndjson(second)
            waited = time.monotonic() - request_started
            first_events = await first_task

    finally:
        await running.stop()

    assert waited >= 0.15
    assert output_text(first_events) == "A\n"
    assert output_text(second_events) == "B\n"
    assert terminal_events(first_events) == [{"type": "exit", "exit_code": 0}]
    assert terminal_events(second_events) == [{"type": "exit", "exit_code": 0}]


@pytest.mark.asyncio
async def test_configurable_concurrency_runs_parallel_streams_independently(tmp_path):
    running = await start_worker(
        make_config(tmp_path, max_concurrency=2, queue_timeout_seconds=0.2)
    )
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=10) as client:

            async def run(command: str):
                async with client.stream(
                    "POST",
                    "/exec",
                    headers=AUTH_HEADERS,
                    json={"command": command},
                ) as response:
                    assert response.status_code == 200
                    events, _ = await collect_ndjson(response)
                    return events

            started_at = time.monotonic()
            first, second = await asyncio.gather(
                run("printf 'A1\\n'; sleep 0.4; printf 'A2\\n'"),
                run("printf 'B1\\n'; sleep 0.4; printf 'B2\\n'"),
            )
            elapsed = time.monotonic() - started_at
    finally:
        await running.stop()

    assert elapsed < 0.75
    assert output_text(first) == "A1\nA2\n"
    assert output_text(second) == "B1\nB2\n"
    assert terminal_events(first) == [{"type": "exit", "exit_code": 0}]
    assert terminal_events(second) == [{"type": "exit", "exit_code": 0}]


@pytest.mark.asyncio
async def test_client_disconnect_terminates_running_command_and_frees_slot(tmp_path):
    running = await start_worker(
        make_config(
            tmp_path,
            max_concurrency=1,
            queue_timeout_seconds=0.2,
            terminate_grace_seconds=0.2,
            default_timeout_seconds=5.0,
            heartbeat_seconds=10.0,
        )
    )
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=5) as client:
            async with client.stream(
                "POST",
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": "echo $$ > disconnect.pid; sleep 30"},
            ) as response:
                async for line in response.aiter_lines():
                    if line and '"started"' in line:
                        break
            pid_file = tmp_path / "disconnect.pid"
            for _ in range(100):
                if pid_file.exists():
                    break
                await asyncio.sleep(0.01)
            assert pid_file.exists()
            pid = int(pid_file.read_text().strip())
            for _ in range(100):
                if not _pid_is_alive(pid):
                    break
                await asyncio.sleep(0.02)
            assert not _pid_is_alive(pid), "command survived client disconnect"

            async with client.stream(
                "POST",
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": "printf 'next\\n'"},
            ) as next_response:
                assert next_response.status_code == 200
                next_events, _ = await collect_ndjson(next_response)
            assert output_text(next_events) == "next\n"
            assert terminal_events(next_events) == [{"type": "exit", "exit_code": 0}]
    finally:
        await running.stop()


@pytest.mark.asyncio
async def test_zero_queue_timeout_accepts_free_slot_and_rejects_immediate_busy(
    tmp_path,
):
    running = await start_worker(
        make_config(tmp_path, max_concurrency=1, queue_timeout_seconds=0)
    )
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=10) as client:
            async with client.stream(
                "POST",
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": "printf 'A\\n'"},
            ) as free_slot:
                assert free_slot.status_code == 200
                events, _ = await collect_ndjson(free_slot)
            assert output_text(events) == "A\n"

            async with client.stream(
                "POST",
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": "sleep 0.4"},
            ) as first:
                started = False
                async for line in first.aiter_lines():
                    if line and '"started"' in line:
                        started = True
                        break
                assert started

                marker = tmp_path / "zero-timeout-busy-marker"
                started_at = time.monotonic()
                second = await client.post(
                    "/exec",
                    headers=AUTH_HEADERS,
                    json={"command": f"touch {marker.name}"},
                )
                elapsed = time.monotonic() - started_at
                assert second.status_code == 503
                assert second.json()["error"]["code"] == "busy"
                assert elapsed < 0.15
                assert not marker.exists()
    finally:
        await running.stop()
