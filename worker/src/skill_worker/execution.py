from __future__ import annotations

import asyncio
import codecs
import os
import signal
from contextlib import suppress
from typing import AsyncIterator

from skill_worker.config import WorkerConfig
from skill_worker.protocol import (
    MAX_OUTPUT_CHUNK_BYTES,
    ExecRequest,
    encode_event,
    output_event_lines,
)

SYSTEM_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def build_clean_environment(config: WorkerConfig) -> dict[str, str]:
    home = str(config.home_dir)
    workspace = str(config.workspace_root)
    env = {
        "HOME": home,
        "USER": "worker",
        "TMPDIR": "/tmp",
        "LANG": "C.UTF-8",
        "TZ": config.tz,
        "PIP_USER": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "UV_CACHE_DIR": f"{home}/.cache/uv",
        "UV_TOOL_DIR": f"{home}/.local/share/uv/tools",
        "UV_TOOL_BIN_DIR": f"{home}/.local/bin",
        "NPM_CONFIG_PREFIX": f"{home}/.local",
        "NPM_CONFIG_CACHE": f"{home}/.npm",
        "XDG_CACHE_HOME": f"{home}/.cache",
        "XDG_CONFIG_HOME": f"{home}/.config",
        "PATH": f"{home}/.local/bin:{workspace}/bin:{SYSTEM_PATH}",
    }
    return env


async def terminate_process_group(
    proc: asyncio.subprocess.Process, grace_seconds: float
) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        await asyncio.wait_for(proc.wait(), timeout=grace_seconds)
    except asyncio.TimeoutError:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        await proc.wait()


async def stream_command(
    request: ExecRequest, config: WorkerConfig
) -> AsyncIterator[bytes]:
    proc: asyncio.subprocess.Process | None = None
    tasks: list[asyncio.Task[None]] = []
    terminal_sent = False
    try:
        try:
            proc = await asyncio.create_subprocess_exec(
                "/bin/bash",
                "--noprofile",
                "--norc",
                "-c",
                request.command,
                cwd=os.fspath(request.cwd),
                env=build_clean_environment(config),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=True,
            )
        except (OSError, ValueError):
            terminal_sent = True
            yield encode_event(
                {
                    "type": "error",
                    "code": "spawn_failed",
                    "message": "failed to start command",
                }
            )
            return

        try:
            yield encode_event({"type": "started"})
            queue: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue(maxsize=8)

            async def pump_output() -> None:
                assert proc is not None and proc.stdout is not None
                while True:
                    chunk = await proc.stdout.read(MAX_OUTPUT_CHUNK_BYTES)
                    if not chunk:
                        await queue.put(("eof", b""))
                        return
                    await queue.put(("data", chunk))

            async def heartbeat_loop() -> None:
                while True:
                    await asyncio.sleep(config.heartbeat_seconds)
                    await queue.put(("heartbeat", b""))

            async def timeout_loop() -> None:
                await asyncio.sleep(request.timeout_seconds)
                await queue.put(("timeout", b""))

            tasks = [
                asyncio.create_task(pump_output()),
                asyncio.create_task(heartbeat_loop()),
                asyncio.create_task(timeout_loop()),
            ]
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            total_output_bytes = 0
            while True:
                kind, payload = await queue.get()
                if kind == "heartbeat":
                    yield encode_event({"type": "heartbeat"})
                    continue
                if kind == "timeout":
                    await terminate_process_group(
                        proc, config.terminate_grace_seconds
                    )
                    terminal_sent = True
                    yield encode_event(
                        {
                            "type": "error",
                            "code": "timeout",
                            "message": "command timed out",
                        }
                    )
                    return
                if kind == "eof":
                    tail = decoder.decode(b"", final=True)
                    for line in output_event_lines(tail):
                        yield line
                    break

                remaining = config.max_output_bytes - total_output_bytes
                if len(payload) > remaining:
                    if remaining > 0:
                        piece = payload[:remaining]
                        total_output_bytes += len(piece)
                        text = decoder.decode(piece, final=False)
                        for line in output_event_lines(text):
                            yield line
                        tail = decoder.decode(b"", final=True)
                        for line in output_event_lines(tail):
                            yield line
                    await terminate_process_group(
                        proc, config.terminate_grace_seconds
                    )
                    terminal_sent = True
                    yield encode_event(
                        {
                            "type": "error",
                            "code": "output_limit",
                            "message": "command output exceeded limit",
                        }
                    )
                    return

                total_output_bytes += len(payload)
                text = decoder.decode(payload, final=False)
                for line in output_event_lines(text):
                    yield line

            returncode = await proc.wait()
            terminal_sent = True
            yield encode_event({"type": "exit", "exit_code": returncode})
        except asyncio.CancelledError:
            raise
        except Exception:
            if proc.returncode is None:
                await terminate_process_group(proc, config.terminate_grace_seconds)
            if not terminal_sent:
                terminal_sent = True
                yield encode_event(
                    {
                        "type": "error",
                        "code": "internal_error",
                        "message": "internal worker error",
                    }
                )
            return
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task
        if proc is not None and proc.returncode is None:
            await terminate_process_group(proc, config.terminate_grace_seconds)
