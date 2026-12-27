from __future__ import annotations

import asyncio
import json
import socket
import sys
from contextlib import suppress
from pathlib import Path
from typing import Any

from skill_worker.config import (
    ConfigError,
    RunnerConfig,
    runner_config_from_env,
)
from skill_worker.execution import stream_command_events
from skill_worker.hardening import (
    disable_core_dumps_and_tracing,
    enable_no_new_privs,
)
from skill_worker.ipc import MAX_IPC_LINE_BYTES
from skill_worker.protocol import ExecRequest


def _safe_error(message: str) -> None:
    print(f"skill-worker runner: {message}", file=sys.stderr)


async def _run_runner(config: RunnerConfig) -> None:
    if config.ipc_fd is None:
        raise ConfigError("WORKER_IPC_FD is required for the runner")
    sock = socket.socket(fileno=config.ipc_fd)
    reader, writer = await asyncio.open_unix_connection(sock=sock)
    write_lock = asyncio.Lock()

    async def send(frame: dict[str, Any]) -> None:
        data = (
            json.dumps(frame, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
            + b"\n"
        )
        async with write_lock:
            writer.write(data)
            await writer.drain()

    tasks: dict[str, asyncio.Task[None]] = {}

    async def handle_exec(frame: dict[str, Any]) -> None:
        command_id = frame["id"]
        terminal_sent = False
        try:
            request = ExecRequest(
                command=frame["command"],
                cwd=Path(frame["cwd"]),
                timeout_seconds=float(frame["timeout_seconds"]),
            )
            async for event in stream_command_events(request, config):
                if event.get("type") in {"exit", "error"}:
                    terminal_sent = True
                with suppress(Exception):
                    await send({"id": command_id, **event})
        except asyncio.CancelledError:
            if not terminal_sent:
                with suppress(Exception):
                    await send(
                        {
                            "id": command_id,
                            "type": "error",
                            "code": "cancelled",
                            "message": "command cancelled",
                        }
                    )
            raise
        except Exception:
            if not terminal_sent:
                with suppress(Exception):
                    await send(
                        {
                            "id": command_id,
                            "type": "error",
                            "code": "internal_error",
                            "message": "internal worker error",
                        }
                    )
        finally:
            tasks.pop(command_id, None)

    try:
        with suppress(Exception):
            await send({"type": "ready"})
        while True:
            line = await reader.readline()
            if not line or len(line) > MAX_IPC_LINE_BYTES:
                break
            try:
                frame = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                break
            if not isinstance(frame, dict):
                break
            frame_type = frame.get("type")
            if frame_type == "exec":
                command_id = frame.get("id")
                if not isinstance(command_id, str) or not command_id:
                    continue
                if not isinstance(frame.get("command"), str) or not isinstance(
                    frame.get("cwd"), str
                ):
                    continue
                timeout = frame.get("timeout_seconds")
                if (
                    isinstance(timeout, bool)
                    or not isinstance(timeout, (int, float))
                    or not (0 < timeout < float("inf"))
                ):
                    continue
                if command_id in tasks:
                    with suppress(Exception):
                        await send(
                            {
                                "id": command_id,
                                "type": "error",
                                "code": "internal_error",
                                "message": "duplicate command id",
                            }
                        )
                    continue
                tasks[command_id] = asyncio.create_task(handle_exec(frame))
            elif frame_type == "cancel":
                command_id = frame.get("id")
                task = tasks.get(command_id) if isinstance(command_id, str) else None
                if task is not None:
                    task.cancel()
    finally:
        pending = list(tasks.values())
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        writer.close()
        with suppress(Exception):
            await writer.wait_closed()


def main() -> None:
    try:
        config = runner_config_from_env()
        enable_no_new_privs()
        disable_core_dumps_and_tracing()
        asyncio.run(_run_runner(config))
    except ConfigError as exc:
        _safe_error(str(exc))
        raise SystemExit(2) from exc
    except Exception:
        _safe_error("failed to run command runner")
        raise SystemExit(2)


if __name__ == "__main__":
    main()
