from __future__ import annotations

import asyncio
import json
import os

import httpx
import pytest

from conftest import AUTH_HEADERS, collect_ndjson


def terminal_events(events: list[dict]) -> list[dict]:
    return [event for event in events if event.get("type") in {"exit", "error"}]


def output_text(events: list[dict]) -> str:
    return "".join(event["data"] for event in events if event.get("type") == "output")


@pytest.mark.asyncio
async def test_command_emits_started_combined_output_and_exit(
    client: httpx.AsyncClient,
):
    command = "printf 'out1\\n'; printf 'err1\\n' >&2; printf 'out2\\n'"
    async with client.stream(
        "POST", "/exec", headers=AUTH_HEADERS, json={"command": command}
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/x-ndjson")
        events, raw_lines = await collect_ndjson(response)

    assert events[0] == {"type": "started"}
    terminals = terminal_events(events)
    assert terminals == [{"type": "exit", "exit_code": 0}]
    assert output_text(events) == "out1\nerr1\nout2\n"
    for line in raw_lines:
        assert line.endswith(b"\n")
        assert len(line) <= 64 * 1024


@pytest.mark.asyncio
async def test_nonzero_exit_is_reported_as_exit_event(client: httpx.AsyncClient):
    async with client.stream(
        "POST",
        "/exec",
        headers=AUTH_HEADERS,
        json={"command": "printf 'bad\\n'; exit 7"},
    ) as response:
        events, _ = await collect_ndjson(response)

    assert events[0] == {"type": "started"}
    assert terminal_events(events) == [{"type": "exit", "exit_code": 7}]
    assert output_text(events) == "bad\n"


@pytest.mark.asyncio
async def test_output_streams_while_command_is_running(
    client: httpx.AsyncClient,
):
    command = "printf 'first\\n'; sleep 0.6; printf 'second\\n'"
    loop = asyncio.get_running_loop()
    started_at = loop.time()
    observed: list[tuple[float, dict]] = []
    async with client.stream(
        "POST", "/exec", headers=AUTH_HEADERS, json={"command": command}
    ) as response:
        async for line in response.aiter_lines():
            if not line:
                continue
            observed.append((loop.time() - started_at, json.loads(line)))

    first_output_at = next(
        timestamp
        for timestamp, event in observed
        if event.get("type") == "output" and "first" in event.get("data", "")
    )
    terminal_at = observed[-1][0]
    assert observed[-1][1] == {"type": "exit", "exit_code": 0}
    assert terminal_at - first_output_at >= 0.3
    assert first_output_at < 0.3
    assert "first\nsecond\n" == "".join(
        event.get("data", "")
        for _, event in observed
        if event.get("type") == "output"
    )


@pytest.mark.asyncio
async def test_invalid_utf8_bytes_are_replaced_in_output(client: httpx.AsyncClient):
    async with client.stream(
        "POST",
        "/exec",
        headers=AUTH_HEADERS,
        json={"command": "printf '\\377ok\\n'"},
    ) as response:
        events, _ = await collect_ndjson(response)

    assert events[0] == {"type": "started"}
    assert output_text(events) == "\ufffdok\n"
    assert terminal_events(events) == [{"type": "exit", "exit_code": 0}]


@pytest.mark.asyncio
async def test_output_chunks_and_ndjson_lines_are_bounded(
    client: httpx.AsyncClient,
):
    command = "head -c 40000 /dev/zero | tr '\\0' a"
    async with client.stream(
        "POST", "/exec", headers=AUTH_HEADERS, json={"command": command}
    ) as response:
        events, raw_lines = await collect_ndjson(response)

    outputs = [event for event in events if event.get("type") == "output"]
    assert len(outputs) >= 3
    assert all(
        len(event["data"].encode("utf-8")) <= 16 * 1024 for event in outputs
    )
    assert output_text(events) == "a" * 40000
    assert all(len(line) <= 64 * 1024 for line in raw_lines)
    assert terminal_events(events) == [{"type": "exit", "exit_code": 0}]


@pytest.mark.asyncio
async def test_json_escaping_keeps_ndjson_lines_within_limit(
    client: httpx.AsyncClient,
):
    command = "printf '\\001%.0s' {1..12000}"
    async with client.stream(
        "POST", "/exec", headers=AUTH_HEADERS, json={"command": command}
    ) as response:
        events, raw_lines = await collect_ndjson(response)

    assert output_text(events) == "\x01" * 12000
    assert all(len(line) <= 64 * 1024 for line in raw_lines)
    outputs = [event for event in events if event.get("type") == "output"]
    assert len(outputs) > 1
    assert all(
        len(event["data"].encode("utf-8")) <= 16 * 1024 for event in outputs
    )


@pytest.mark.asyncio
async def test_cwd_defaults_to_workspace_and_resolves_symlinks(
    client: httpx.AsyncClient, tmp_path
):
    sub = tmp_path / "sub"
    sub.mkdir()
    link = tmp_path / "sub-link"
    link.symlink_to(sub, target_is_directory=True)
    canonical_sub = str(sub.resolve())

    async with client.stream(
        "POST", "/exec", headers=AUTH_HEADERS, json={"command": "pwd"}
    ) as response:
        default_events, _ = await collect_ndjson(response)
    assert output_text(default_events) == f"{tmp_path.resolve()}\n"

    async with client.stream(
        "POST",
        "/exec",
        headers=AUTH_HEADERS,
        json={"command": "pwd", "cwd": "sub-link"},
    ) as response:
        symlink_events, _ = await collect_ndjson(response)
    assert output_text(symlink_events) == f"{canonical_sub}\n"

    async with client.stream(
        "POST",
        "/exec",
        headers=AUTH_HEADERS,
        json={"command": "pwd", "cwd": "sub/.."},
    ) as response:
        parent_events, _ = await collect_ndjson(response)
    assert output_text(parent_events) == f"{tmp_path.resolve()}\n"


@pytest.mark.asyncio
async def test_command_runs_noninteractive_with_devnull_stdin(
    client: httpx.AsyncClient,
):
    command = (
        "read line && echo got:$line || echo eof; "
        "test -t 0 && echo tty || echo no-tty; "
        "[ -z \"$BASH_ENV\" ] && echo no-bash-env; "
        "[ -z \"$ENV\" ] && echo no-env"
    )
    async with client.stream(
        "POST", "/exec", headers=AUTH_HEADERS, json={"command": command}
    ) as response:
        events, _ = await collect_ndjson(response)

    text = output_text(events)
    assert "eof\n" in text
    assert "no-tty\n" in text
    assert "no-bash-env\n" in text
    assert "no-env\n" in text
    assert terminal_events(events) == [{"type": "exit", "exit_code": 0}]


@pytest.mark.asyncio
async def test_shell_syntax_error_is_a_normal_nonzero_exit(
    client: httpx.AsyncClient,
):
    async with client.stream(
        "POST",
        "/exec",
        headers=AUTH_HEADERS,
        json={"command": "if then"},
    ) as response:
        events, _ = await collect_ndjson(response)

    terminals = terminal_events(events)
    assert len(terminals) == 1
    assert terminals[0]["type"] == "exit"
    assert terminals[0]["exit_code"] != 0
    assert events[0] == {"type": "started"}


def _pid_is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@pytest.mark.asyncio
async def test_timeout_terminates_process_tree_and_emits_distinct_error(
    client: httpx.AsyncClient, tmp_path
):
    command = "echo $$ > timeout.pid; sleep 30"
    loop = asyncio.get_running_loop()
    started_at = loop.time()
    async with client.stream(
        "POST",
        "/exec",
        headers=AUTH_HEADERS,
        json={"command": command, "timeout": 0.2},
    ) as response:
        events, _ = await collect_ndjson(response)
    elapsed = loop.time() - started_at

    assert events[0] == {"type": "started"}
    terminals = terminal_events(events)
    assert len(terminals) == 1
    assert terminals[0]["type"] == "error"
    assert terminals[0]["code"] == "timeout"
    assert elapsed < 3
    pid_file = tmp_path / "timeout.pid"
    assert pid_file.exists()
    pid = int(pid_file.read_text().strip())
    assert not _pid_is_alive(pid)


@pytest.mark.asyncio
async def test_hard_output_cap_terminates_and_streams_partial_prefix(tmp_path):
    from conftest import make_config, start_worker

    running = await start_worker(make_config(tmp_path, max_output_bytes=1000))
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=10) as client:
            command = "echo $$ > cap.pid; head -c 200000 /dev/zero | tr '\\0' a"
            async with client.stream(
                "POST",
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": command},
            ) as response:
                events, raw_lines = await collect_ndjson(response)
    finally:
        await running.stop()

    assert events[0] == {"type": "started"}
    streams = output_text(events)
    assert 0 < len(streams.encode("utf-8")) <= 1000
    terminals = terminal_events(events)
    assert len(terminals) == 1
    assert terminals[0]["type"] == "error"
    assert terminals[0]["code"] == "output_limit"
    assert all(len(line) <= 64 * 1024 for line in raw_lines)
    pid = int((tmp_path / "cap.pid").read_text().strip())
    assert not _pid_is_alive(pid)


@pytest.mark.asyncio
async def test_heartbeats_emit_while_running_but_not_as_output(tmp_path):
    from conftest import make_config, start_worker

    running = await start_worker(make_config(tmp_path, heartbeat_seconds=0.05))
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=10) as client:
            async with client.stream(
                "POST",
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": "sleep 0.28; printf 'done\\n'"},
            ) as response:
                events, _ = await collect_ndjson(response)
    finally:
        await running.stop()

    assert events[0] == {"type": "started"}
    heartbeats = [event for event in events if event.get("type") == "heartbeat"]
    assert len(heartbeats) >= 2
    assert all(event == {"type": "heartbeat"} for event in heartbeats)
    outputs = [event for event in events if event.get("type") == "output"]
    assert all(event["data"] != "" for event in outputs)
    assert output_text(events) == "done\n"
    assert events[-1] == {"type": "exit", "exit_code": 0}
    assert len(terminal_events(events)) == 1


@pytest.mark.asyncio
async def test_exact_output_cap_is_not_an_error(tmp_path):
    from conftest import make_config, start_worker

    running = await start_worker(make_config(tmp_path, max_output_bytes=10))
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=10) as client:
            async with client.stream(
                "POST",
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": "printf '0123456789'"},
            ) as response:
                events, _ = await collect_ndjson(response)
    finally:
        await running.stop()

    assert output_text(events) == "0123456789"
    assert terminal_events(events) == [{"type": "exit", "exit_code": 0}]


@pytest.mark.asyncio
async def test_default_timeout_applies_when_request_omits_timeout(tmp_path):
    from conftest import make_config, start_worker

    running = await start_worker(
        make_config(
            tmp_path,
            default_timeout_seconds=0.2,
            max_timeout_seconds=5.0,
        )
    )
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=10) as client:
            async with client.stream(
                "POST",
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": "sleep 5"},
            ) as response:
                events, _ = await collect_ndjson(response)
    finally:
        await running.stop()

    assert terminal_events(events) == [
        {
            "type": "error",
            "code": "timeout",
            "message": "command timed out",
        }
    ]
