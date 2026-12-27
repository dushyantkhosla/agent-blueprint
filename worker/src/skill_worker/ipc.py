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


class CommandControl:
    """Handle the server can use to cancel one active runner command."""

    def __init__(self) -> None:
        self._runner: RunnerClient | None = None
        self._command_id: str | None = None
        self._terminal = False

    def _bind(self, runner: RunnerClient, command_id: str) -> None:
        self._runner = runner
        self._command_id = command_id
        self._terminal = False

    def _mark_terminal(self) -> None:
        self._terminal = True

    def _detach(self) -> None:
        self._terminal = True
        self._runner = None
        self._command_id = None

    async def cancel(self, reason: str = "cancelled") -> None:
        if (
            self._terminal
            or self._runner is None
            or self._command_id is None
        ):
            return
        with suppress(Exception):
            await self._runner._send_frame(
                {"type": "cancel", "id": self._command_id, "reason": reason}
            )


class RunnerClient:
    """Control-server side of the anonymous runner socketpair IPC."""

    def __init__(
        self,
        *,
        on_disconnected: Callable[[], None] | None = None,
        on_fence: Callable[[str, str], None] | None = None,
        on_shutdown_done: Callable[[bool], None] | None = None,
        cancel_wait_timeout: float = 30.0,
    ) -> None:
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._read_task: asyncio.Task[None] | None = None
        self._write_lock = asyncio.Lock()
        self._pending: dict[str, asyncio.Queue[Any]] = {}
        self._ready = asyncio.Event()
        self._closed = False
        self.workspace_writable = True
        self.workspace_errors: tuple[str, ...] = ()
        self._on_disconnected = on_disconnected
        self._on_fence = on_fence
        self._on_shutdown_done = on_shutdown_done
        self._cancel_wait_timeout = cancel_wait_timeout
        self._shutdown_done = asyncio.Event()
        self.shutdown_verified: bool | None = None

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
        self._reader, self._writer = await asyncio.open_unix_connection(
            sock=sock, limit=MAX_IPC_LINE_BYTES
        )
        self._closed = False
        self._ready.clear()
        self.workspace_writable = True
        self.workspace_errors = ()
        self._shutdown_done.clear()
        self.shutdown_verified = None
        self._read_task = asyncio.create_task(self._read_loop())

    def set_cancel_wait_timeout(self, timeout: float) -> None:
        self._cancel_wait_timeout = timeout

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

    async def send_shutdown(self) -> None:
        await self._send_frame({"type": "shutdown"})

    async def send_fence(self, reason: str) -> None:
        await self._send_frame({"type": "fence", "reason": reason})

    async def wait_shutdown_done(self, timeout: float) -> bool | None:
        try:
            await asyncio.wait_for(self._shutdown_done.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return None
        return self.shutdown_verified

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
                frame_type = frame.get("type")
                if frame_type == "ready":
                    self.workspace_writable = (
                        frame.get("workspace_writable") is not False
                    )
                    errors = frame.get("workspace_errors")
                    if isinstance(errors, list):
                        self.workspace_errors = tuple(
                            item for item in errors if isinstance(item, str)
                        )
                    else:
                        self.workspace_errors = ()
                    self._ready.set()
                    continue
                if frame_type == "fence":
                    phase = frame.get("phase")
                    reason = frame.get("reason")
                    if self._on_fence is not None:
                        with suppress(Exception):
                            self._on_fence(
                                phase if isinstance(phase, str) else "",
                                reason if isinstance(reason, str) else "",
                            )
                    continue
                if frame_type == "shutdown_done":
                    self.shutdown_verified = frame.get("verified") is True
                    self._shutdown_done.set()
                    if self._on_shutdown_done is not None:
                        with suppress(Exception):
                            self._on_shutdown_done(self.shutdown_verified)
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
            self.workspace_writable = False
            for queue in list(self._pending.values()):
                with suppress(Exception):
                    queue.put_nowait(DISCONNECTED_EVENT)
            self._shutdown_done.set()
            if self._on_disconnected is not None:
                with suppress(Exception):
                    self._on_disconnected()

    async def execute(
        self,
        request: ExecRequest,
        *,
        control: CommandControl | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        if not self.connected:
            yield {
                "type": "error",
                "code": "spawn_failed",
                "message": "command runner is not connected",
            }
            return
        command_id = uuid.uuid4().hex
        queue: asyncio.Queue[Any] = asyncio.Queue()
        self._pending[command_id] = queue
        if control is not None:
            control._bind(self, command_id)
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
                if control is not None:
                    control._mark_terminal()
                yield {
                    "type": "error",
                    "code": "spawn_failed",
                    "message": "failed to send command to runner",
                }
                terminal = True
                return
            while True:
                item = await queue.get()
                if item is DISCONNECTED_EVENT:
                    # Runner loss after delivery is an uncertain outcome: end
                    # the stream without a terminal event and never retry.
                    return
                event = {key: value for key, value in item.items() if key != "id"}
                event_type = event.get("type")
                if event_type in {"exit", "error"}:
                    terminal = True
                    if control is not None:
                        control._mark_terminal()
                yield event
                if terminal:
                    return
        finally:
            self._pending.pop(command_id, None)
            if control is not None:
                control._detach()
            if not terminal and not self._closed:
                with suppress(Exception):
                    await self._send_frame(
                        {"type": "cancel", "id": command_id, "reason": "cancelled"}
                    )
                deadline = (
                    asyncio.get_running_loop().time() + self._cancel_wait_timeout
                )
                while True:
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        break
                    try:
                        item = await asyncio.wait_for(
                            queue.get(), timeout=remaining
                        )
                    except asyncio.TimeoutError:
                        break
                    if item is DISCONNECTED_EVENT:
                        break
                    if item.get("type") in {"exit", "error"}:
                        break

    async def close(self) -> None:
        self._closed = True
        self._ready.clear()
        for queue in list(self._pending.values()):
            with suppress(Exception):
                queue.put_nowait(DISCONNECTED_EVENT)
        self._shutdown_done.set()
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
