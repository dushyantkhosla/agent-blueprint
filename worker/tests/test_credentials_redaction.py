from __future__ import annotations

import asyncio

import httpx
import pytest

from conftest import (
    AUTH_HEADERS,
    TOKEN,
    collect_ndjson,
    make_config,
    start_worker,
)


def output_text(events: list[dict]) -> str:
    return "".join(event["data"] for event in events if event.get("type") == "output")


def terminal_events(events: list[dict]) -> list[dict]:
    return [event for event in events if event.get("type") in {"exit", "error"}]


def parse_env_lines(text: str) -> dict[str, str]:
    env: dict[str, str] = {}
    for line in text.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        env[key] = value
    return env


@pytest.mark.asyncio
async def test_command_environment_is_clean_and_includes_only_worker_credentials(
    tmp_path,
):
    running = await start_worker(
        make_config(tmp_path),
        credentials={
            "OPENROUTER_API_KEY": "worker-scoped-key-value",
            "EMPTY_CREDENTIAL": "",
        },
    )
    command = (
        "env | cut -d= -f1 | sort; "
        "printf '%s\\n' '---'; "
        "printf 'HOME=%s\\n' \"$HOME\"; "
        "printf 'USER=%s\\n' \"$USER\"; "
        "printf 'TMPDIR=%s\\n' \"$TMPDIR\"; "
        "printf 'LANG=%s\\n' \"$LANG\"; "
        "printf 'TZ=%s\\n' \"$TZ\"; "
        "printf 'PIP_USER=%s\\n' \"$PIP_USER\"; "
        "printf 'PYTHONDONTWRITEBYTECODE=%s\\n' \"$PYTHONDONTWRITEBYTECODE\"; "
        "printf 'UV_CACHE_DIR=%s\\n' \"$UV_CACHE_DIR\"; "
        "printf 'UV_TOOL_DIR=%s\\n' \"$UV_TOOL_DIR\"; "
        "printf 'UV_TOOL_BIN_DIR=%s\\n' \"$UV_TOOL_BIN_DIR\"; "
        "printf 'NPM_CONFIG_PREFIX=%s\\n' \"$NPM_CONFIG_PREFIX\"; "
        "printf 'NPM_CONFIG_CACHE=%s\\n' \"$NPM_CONFIG_CACHE\"; "
        "printf 'XDG_CACHE_HOME=%s\\n' \"$XDG_CACHE_HOME\"; "
        "printf 'XDG_CONFIG_HOME=%s\\n' \"$XDG_CONFIG_HOME\"; "
        "printf 'PATH=%s\\n' \"$PATH\"; "
        "test \"${OPENROUTER_API_KEY-unset}\" = 'worker-scoped-key-value' && echo credential-ok; "
        "test \"${EMPTY_CREDENTIAL+x}\" = x && echo empty-set"
    )
    try:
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
    key_part, value_part = output_text(events).split("---\n", 1)
    keys = set(key_part.splitlines())
    home = str(tmp_path / "home")
    workspace = str(tmp_path)
    expected_keys = {
        "HOME",
        "USER",
        "TMPDIR",
        "LANG",
        "TZ",
        "PIP_USER",
        "PYTHONDONTWRITEBYTECODE",
        "UV_CACHE_DIR",
        "UV_TOOL_DIR",
        "UV_TOOL_BIN_DIR",
        "NPM_CONFIG_PREFIX",
        "NPM_CONFIG_CACHE",
        "XDG_CACHE_HOME",
        "XDG_CONFIG_HOME",
        "PATH",
        "OPENROUTER_API_KEY",
        "EMPTY_CREDENTIAL",
    }
    assert expected_keys <= keys
    assert keys - expected_keys <= {"PWD", "SHLVL", "_"}
    env = parse_env_lines(value_part)
    assert env == {
        "HOME": home,
        "USER": "worker",
        "TMPDIR": "/tmp",
        "LANG": "C.UTF-8",
        "TZ": "UTC",
        "PIP_USER": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "UV_CACHE_DIR": f"{home}/.cache/uv",
        "UV_TOOL_DIR": f"{home}/.local/share/uv/tools",
        "UV_TOOL_BIN_DIR": f"{home}/.local/bin",
        "NPM_CONFIG_PREFIX": f"{home}/.local",
        "NPM_CONFIG_CACHE": f"{home}/.npm",
        "XDG_CACHE_HOME": f"{home}/.cache",
        "XDG_CONFIG_HOME": f"{home}/.config",
        "PATH": f"{home}/.local/bin:{workspace}/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    }


@pytest.mark.asyncio
async def test_credentials_and_token_are_redacted_across_output_chunks(tmp_path):
    credential = "worker-credential-split-secret-987654"
    running = await start_worker(
        make_config(tmp_path),
        credentials={"SPLIT_SECRET": credential},
    )
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=10) as client:
            async with client.stream(
                "POST",
                "/exec",
                headers=AUTH_HEADERS,
                json={
                    "command": (
                        "printf 'prefix-'; "
                        f"printf '%s' '{credential[:17]}'; "
                        "sleep 0.2; "
                        f"printf '%s' '{credential[17:]}'; "
                        "printf '%s' '-'; "
                        "sleep 0.2; "
                        f"printf '%s' '{TOKEN[:9]}'; "
                        "sleep 0.2; "
                        f"printf '%s' '{TOKEN[9:]}'; "
                        "printf '%s\\n' '-suffix'"
                    )
                },
            ) as response:
                events, _ = await collect_ndjson(response)
    finally:
        await running.stop()

    text = output_text(events)
    assert text == "prefix-[REDACTED]-[REDACTED]-suffix\n"
    assert credential not in text
    assert TOKEN not in text
    assert terminal_events(events) == [{"type": "exit", "exit_code": 0}]


@pytest.mark.asyncio
async def test_configured_provider_name_uses_worker_value_not_agent_value(tmp_path):
    running = await start_worker(
        make_config(tmp_path),
        credentials={"OPENROUTER_API_KEY": "worker-only-spend-capped-key"},
    )
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=10) as client:
            async with client.stream(
                "POST",
                "/exec",
                headers=AUTH_HEADERS,
                json={
                    "command": (
                        "printf '%s' \"$OPENROUTER_API_KEY\"; "
                        "printf ' agent:%s' \"${PWA_AUTH_TOKEN:-absent}\"; "
                        "printf ' token:%s\\n' \"${WORKER_AUTH_TOKEN:-absent}\""
                    )
                },
            ) as response:
                events, _ = await collect_ndjson(response)
    finally:
        await running.stop()

    assert output_text(events) == "[REDACTED] agent:absent token:absent\n"


@pytest.mark.asyncio
async def test_overlapping_credentials_are_redacted_without_leaking_longer_suffix(
    tmp_path,
):
    running = await start_worker(
        make_config(tmp_path),
        credentials={
            "SHORT_SECRET": "overlap-secret",
            "LONG_SECRET": "overlap-secret-123",
        },
    )
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=10) as client:
            async with client.stream(
                "POST",
                "/exec",
                headers=AUTH_HEADERS,
                json={
                    "command": (
                        "printf '%s' 'overlap-secret'; sleep 0.2; printf '%s\\n' '-123'"
                    )
                },
            ) as response:
                events, _ = await collect_ndjson(response)
    finally:
        await running.stop()

    assert output_text(events) == "[REDACTED]\n"


@pytest.mark.asyncio
async def test_credential_redaction_expansion_enforces_streamed_output_cap(tmp_path):
    cap = 15
    running = await start_worker(
        make_config(tmp_path, max_output_bytes=cap),
        credentials={"SHORT_SECRET": "x"},
    )
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=5) as client:
            async with client.stream(
                "POST",
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": "printf 'xxx'; sleep 1"},
            ) as response:
                events, _ = await collect_ndjson(response)
    finally:
        await running.stop()

    streamed = output_text(events).encode("utf-8")
    assert 0 < len(streamed) <= cap
    assert terminal_events(events) == [
        {
            "type": "error",
            "code": "output_limit",
            "message": "command output exceeded limit",
        }
    ]


@pytest.mark.asyncio
async def test_token_redaction_expansion_enforces_streamed_output_cap(tmp_path):
    cap = 15
    running = await start_worker(
        make_config(tmp_path, max_output_bytes=cap, auth_token="s")
    )
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=5) as client:
            async with client.stream(
                "POST",
                "/exec",
                headers={"Authorization": "Bearer s"},
                json={"command": "printf 'sss'; sleep 1"},
            ) as response:
                events, _ = await collect_ndjson(response)
    finally:
        await running.stop()

    streamed = output_text(events).encode("utf-8")
    assert 0 < len(streamed) <= cap
    assert terminal_events(events) == [
        {
            "type": "error",
            "code": "output_limit",
            "message": "command output exceeded limit",
        }
    ]


@pytest.mark.asyncio
async def test_redaction_expansion_overrides_natural_exit_with_output_limit(tmp_path):
    cap = 15
    running = await start_worker(
        make_config(tmp_path, max_output_bytes=cap),
        credentials={"SHORT_SECRET": "x"},
    )
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=5) as client:
            async with client.stream(
                "POST",
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": "printf 'xxx'"},
            ) as response:
                events, _ = await collect_ndjson(response)
    finally:
        await running.stop()

    streamed = output_text(events).encode("utf-8")
    assert 0 < len(streamed) <= cap
    assert terminal_events(events) == [
        {
            "type": "error",
            "code": "output_limit",
            "message": "command output exceeded limit",
        }
    ]


@pytest.mark.asyncio
async def test_output_cap_does_not_emit_truncated_credential_prefix(tmp_path):
    secret = "worker-secret-prefix-must-not-leak"
    cap = 15
    running = await start_worker(
        make_config(tmp_path, max_output_bytes=cap),
        credentials={"PREFIX_SECRET": secret},
    )
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=5) as client:
            async with client.stream(
                "POST",
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": f"printf 'prefix-%s' '{secret}'"},
            ) as response:
                events, _ = await collect_ndjson(response)
    finally:
        await running.stop()

    streamed = output_text(events)
    assert len(streamed.encode("utf-8")) <= cap
    assert secret[:8] not in streamed
    assert secret not in streamed
    assert terminal_events(events) == [
        {
            "type": "error",
            "code": "output_limit",
            "message": "command output exceeded limit",
        }
    ]


@pytest.mark.asyncio
async def test_output_cap_smaller_than_secret_redacts_before_truncating(tmp_path):
    secret = "worker-secret-longer-than-cap"
    cap = 5
    running = await start_worker(
        make_config(tmp_path, max_output_bytes=cap),
        credentials={"SMALL_CAP_SECRET": secret},
    )
    try:
        async with httpx.AsyncClient(base_url=running.url, timeout=5) as client:
            async with client.stream(
                "POST",
                "/exec",
                headers=AUTH_HEADERS,
                json={"command": f"printf '%s' '{secret}'"},
            ) as response:
                events, _ = await collect_ndjson(response)
    finally:
        await running.stop()

    streamed = output_text(events)
    assert len(streamed.encode("utf-8")) <= cap
    assert secret[:4] not in streamed
    assert terminal_events(events) == [
        {
            "type": "error",
            "code": "output_limit",
            "message": "command output exceeded limit",
        }
    ]
