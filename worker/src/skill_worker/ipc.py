from __future__ import annotations

import asyncio
import json
import socket
import uuid
from contextlib import suppress
from typing import Any, AsyncIterator, Callable

from skill_worker.protocol import ExecRequest

MAX_IPC_LINE_BYTES = 256 * 1024
DISCONNECTED_EVENT = object()


class RunnerClient:
    """Control-server side of the anonymous runner socketpair IPC."""

    def __init__(
        self,
        *,
        on_disconnected: Callable[[], None] | None = None,
    ) -> None:
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._read_task: asyncio.Task[None] | None = None
        self._write_lock = asyncio.Lock()
        self._pending: dict[str, asyncio.Queue[Any]] = {}
        self._ready = asyncio.Event()
        self._closed = False
        self._on_disconnected = on_disconnected

    @property
    def ready(self) -> bool:
        return self._ready.is_set() and not self._closed

    @property
    def connected(self) -> bool:
        return (
            self._writer is not None
            and not self._closed
            and self._reader is not None
        )

    async def connect_socket(self, sock: socket.socket) -> None:
        self._reader, self._writer = await asyncio.open_unix_connection(sock=sock)
        self._closed = False
        self._read_task = asyncio.create_task(self._read_loop())

    async def wait_ready(self, timeout: float = 10.0) -> None:
        try:
            await asyncio.wait_for(self._ready.wait(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise ConnectionError("runner did not become ready") from exc
        if self._closed:
            raise ConnectionError("runner connection closed before ready")

    async def _send_frame(self, frame: dict[str, Any]) -> None:
        if self._writer is None or self._closed:
            raise ConnectionError("runner is not connected")
        data = (
            json.dumps(frame, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
            + b"\n"
        )
        async with self._write_lock:
            if self._writer is None or self._closed:
                raise ConnectionError("runner is not connected")
            self._writer.write(data)
            await self._writer.drain()

    async def _read_loop(self) -> None:
        assert self._reader is not None
        try:
            while True:
                line = await self._reader.readline()
                if not line or len(line) > MAX_IPC_LINE_BYTES:
                    break
                try:
                    frame = json.loads(line.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    break
                if not isinstance(frame, dict):
                    break
                if frame.get("type") == "ready":
                    self._ready.set()
                    continue
                command_id = frame.get("id")
                if not isinstance(command_id, str):
                    continue
                queue = self._pending.get(command_id)
                if queue is not None:
                    await queue.put(frame)
        except Exception:
            pass
        finally:
            self._closed = True
            self._ready.clear()
            for queue in list(self._pending.values()):
                with suppress(Exception):
                    queue.put_nowait(DISCONNECTED_EVENT)
            if self._on_disconnected is not None:
                with suppress(Exception):
                    self._on_disconnected()

    async def execute(self, request: ExecRequest) -> AsyncIterator[dict[str, Any]]:
        if not self.connected:
            yield {
                "type": "error",
                "code": "internal_error",
                "message": "runner is not connected",
            }
            return
        command_id = uuid.uuid4().hex
        queue: asyncio.Queue[Any] = asyncio.Queue()
        self._pending[command_id] = queue
        terminal = False
        try:
            try:
                await self._send_frame(
                    {
                        "type": "exec",
                        "id": command_id,
                        "command": request.command,
                        "cwd": str(request.cwd),
                        "timeout_seconds": float(request.timeout_seconds),
                    }
                )
            except Exception:
                yield {
                    "type": "error",
                    "code": "internal_error",
                    "message": "failed to send command to runner",
                }
                terminal = True
                return
            while True:
                item = await queue.get()
                if item is DISCONNECTED_EVENT:
                    terminal = True
                    yield {
                        "type": "error",
                        "code": "internal_error",
                        "message": "runner connection lost",
                    }
                    return
                event = {key: value for key, value in item.items() if key != "id"}
                event_type = event.get("type")
                if event_type in {"exit", "error"}:
                    terminal = True
                yield event
                if terminal:
                    return
        finally:
            self._pending.pop(command_id, None)
            if not terminal and not self._closed:
                with suppress(Exception):
                    await self._send_frame({"type": "cancel", "id": command_id})

    async def close(self) -> None:
        self._closed = True
        self._ready.clear()
        for queue in list(self._pending.values()):
            with suppress(Exception):
                queue.put_nowait(DISCONNECTED_EVENT)
        if self._read_task is not None:
            self._read_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._read_task
            self._read_task = None
        if self._writer is not None:
            self._writer.close()
            with suppress(Exception):
                await self._writer.wait_closed()
            self._writer = None
        self._reader = None
