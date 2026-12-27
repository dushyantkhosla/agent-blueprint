from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any, Callable

from skill_worker.config import WorkerConfig
from skill_worker.execution import build_clean_environment
from skill_worker.protocol import ExecRequest, encode_event

IPC_LINE_LIMIT = 256 * 1024
MINIMAL_PROCESS_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


class CommandStartError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class RunnerClient:
    def __init__(
        self,
        config: WorkerConfig,
        *,
        on_message: Callable[[dict[str, Any]], None],
        on_lost: Callable[[int | None], None],
    ) -> None:
        self.config = config
        self._on_message = on_message
        self._on_lost = on_lost
        self.process: asyncio.subprocess.Process | None = None
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._write_lock = asyncio.Lock()
        self._reader_task: asyncio.Task[None] | None = None
        self._watch_task: asyncio.Task[None] | None = None
        self._ready = asyncio.Event()
        self._shutdown_done = asyncio.Event()
        self.shutdown_verified: bool | None = None
        self._lost_notified = False
        self._closed = False

    async def start(self) -> None:
        parent_sock, child_sock = socket.socketpair()
        try:
            try:
                self.process = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-I",
                    "-u",
                    "-m",
                    "skill_worker.runner",
                    "--ipc-fd",
                    str(child_sock.fileno()),
                    "--grace-seconds",
                    str(self.config.terminate_grace_seconds),
                    "--verify-timeout-seconds",
                    str(self.config.cleanup_verify_timeout_seconds),
                    pass_fds=(child_sock.fileno(),),
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                    env={"PATH": MINIMAL_PROCESS_PATH, "LANG": "C.UTF-8"},
                    limit=IPC_LINE_LIMIT,
                )
            except OSError as exc:
                raise RuntimeError("failed to start worker runner") from exc
        finally:
            child_sock.close()

        parent_sock.setblocking(False)
        self._reader, self._writer = await asyncio.open_connection(
            sock=parent_sock, limit=IPC_LINE_LIMIT
        )
        self._reader_task = asyncio.create_task(self._read_loop())
        self._watch_task = asyncio.create_task(self._watch_process())
        try:
            await asyncio.wait_for(self._ready.wait(), timeout=10.0)
        except asyncio.TimeoutError as exc:
            await self.kill()
            raise RuntimeError("worker runner did not become ready") from exc

    async def send(self, message: dict[str, Any]) -> bool:
        writer = self._writer
        if writer is None or writer.is_closing():
            return False
        data = (
            json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
            + b"\n"
        )
        async with self._write_lock:
            try:
                writer.write(data)
                await writer.drain()
                return True
            except (BrokenPipeError, ConnectionResetError, OSError):
                return False

    async def _read_loop(self) -> None:
        reader = self._reader
        assert reader is not None
        while True:
            try:
                raw_line = await reader.readline()
            except (ConnectionError, OSError, ValueError):
                raw_line = b""
            if not raw_line:
                self._shutdown_done.set()
                self._notify_lost()
                return
            try:
                message = json.loads(raw_line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(message, dict):
                continue
            message_type = message.get("type")
            if message_type == "ready":
                self._ready.set()
                continue
            if message_type == "shutdown_done":
                verified = message.get("verified")
                self.shutdown_verified = verified is True
                self._shutdown_done.set()
                self._on_message(message)
                continue
            self._on_message(message)

    async def _watch_process(self) -> None:
        process = self.process
        if process is None:
            return
        try:
            returncode = await process.wait()
        except asyncio.CancelledError:
            raise
        if self._reader_task is not None and not self._reader_task.done():
            with suppress(asyncio.TimeoutError, asyncio.CancelledError, Exception):
                await asyncio.wait_for(
                    asyncio.shield(self._reader_task), timeout=1.0
                )
        self._notify_lost(returncode)

    def _notify_lost(self, returncode: int | None = None) -> None:
        if self._closed or self._lost_notified:
            return
        self._lost_notified = True
        self._shutdown_done.set()
        self._on_lost(returncode)

    async def wait_shutdown_done(self, timeout: float) -> bool | None:
        try:
            await asyncio.wait_for(self._shutdown_done.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return None
        return self.shutdown_verified

    async def close(self, timeout: float = 3.0) -> int | None:
        self._closed = True
        if self._reader_task is not None:
            try:
                await asyncio.wait_for(
                    asyncio.shield(self._reader_task), timeout=timeout
                )
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                self._reader_task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await self._reader_task
        returncode: int | None = None
        process = self.process
        if process is not None:
            try:
                returncode = await asyncio.wait_for(process.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                await self.kill()
                returncode = process.returncode
            except asyncio.CancelledError:
                raise
        if self._watch_task is not None:
            if not self._watch_task.done():
                self._watch_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await self._watch_task
        writer = self._writer
        if writer is not None:
            with suppress(Exception):
                writer.close()
                await writer.wait_closed()
        return returncode

    async def kill(self) -> None:
        process = self.process
        if process is not None and process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            with suppress(asyncio.TimeoutError, asyncio.CancelledError):
                await asyncio.wait_for(process.wait(), timeout=1.0)


@dataclass
class CommandSession:
    id: str
    lease: Any
    queue: asyncio.Queue[dict[str, Any]] = field(default_factory=asyncio.Queue)
    terminal: bool = False
    runner_lost: bool = False
    released: bool = False
    cancel_requested: bool = False
    cleaned: asyncio.Event = field(default_factory=asyncio.Event)

    def release_lease(self) -> None:
        if not self.released:
            self.released = True
            self.lease.release()


class WorkerRuntime:
    def __init__(
        self,
        config: WorkerConfig,
        *,
        on_fatal: Callable[[int], None] | None = None,
    ) -> None:
        self.config = config
        self.fenced = False
        self.shutting_down = False
        self.fatal_exit_code: int | None = None
        self.on_fatal = on_fatal
        self.runner_available = False
        self._runner: RunnerClient | None = None
        self.sessions: dict[str, CommandSession] = {}
        self._next_session_id = 0
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._shutdown_task: asyncio.Task[None] | None = None
        self._shutdown_done_received = False
        self._shutdown_verified: bool | None = None
        self._fatal_notified = False

    async def start(self) -> None:
        self._runner = RunnerClient(
            self.config,
            on_message=self._on_runner_message,
            on_lost=self._on_runner_lost,
        )
        await self._runner.start()
        self.runner_available = True

    def _trigger_fatal(self, code: int) -> None:
        if self.fatal_exit_code is None:
            self.fatal_exit_code = code
        self.fenced = True
        if not self._fatal_notified:
            self._fatal_notified = True
            if self.on_fatal is not None:
                with suppress(Exception):
                    self.on_fatal(code)

    def _remove_session(self, session: CommandSession) -> None:
        self.sessions.pop(session.id, None)
        session.release_lease()
        session.cleaned.set()

    def _fail_sessions_without_terminal(self) -> None:
        for session in list(self.sessions.values()):
            if not session.terminal and not session.runner_lost:
                session.runner_lost = True
                session.queue.put_nowait({"type": "__runner_lost__"})
            self._remove_session(session)

    def _on_runner_message(self, message: dict[str, Any]) -> None:
        message_type = message.get("type")
        if message_type == "fence":
            phase = message.get("phase")
            if phase == "started":
                self.fenced = True
            elif phase == "verified":
                if not self.shutting_down and self.fatal_exit_code is None:
                    self.fenced = False
            elif phase == "unverified":
                self.fenced = True
                self._fail_sessions_without_terminal()
                self._trigger_fatal(1)
            return
        if message_type == "shutdown_done":
            self._shutdown_done_received = True
            verified = message.get("verified")
            self._shutdown_verified = verified is True
            if not self._shutdown_verified:
                self.fenced = True
                self._trigger_fatal(1)
            return
        session_id = message.get("id")
        if not isinstance(session_id, str):
            return
        session = self.sessions.get(session_id)
        if session is None or session.terminal or session.runner_lost:
            return
        if message_type == "started":
            session.queue.put_nowait({"type": "started"})
        elif message_type == "output":
            data = message.get("data")
            if not isinstance(data, str):
                return
            session.queue.put_nowait({"type": "output", "data": data})
        elif message_type == "exit":
            exit_code = message.get("exit_code")
            if not isinstance(exit_code, int) or isinstance(exit_code, bool):
                return
            session.terminal = True
            session.queue.put_nowait({"type": "exit", "exit_code": exit_code})
            self._remove_session(session)
        elif message_type == "error":
            code = message.get("code")
            text = message.get("message")
            if not isinstance(code, str) or not isinstance(text, str):
                return
            session.terminal = True
            session.queue.put_nowait(
                {"type": "error", "code": code, "message": text}
            )
            self._remove_session(session)
        elif message_type == "rejected":
            code = message.get("code")
            session.terminal = True
            session.queue.put_nowait(
                {
                    "type": "error",
                    "code": "spawn_failed",
                    "message": (
                        "worker is fenced"
                        if code == "fenced"
                        else "worker is shutting down"
                    ),
                }
            )
            self._remove_session(session)

    def _on_runner_lost(self, returncode: int | None) -> None:
        self.runner_available = False
        if self.shutting_down:
            if self._shutdown_done_received and self._shutdown_verified:
                self._fail_sessions_without_terminal()
                return
            self.fenced = True
            self._fail_sessions_without_terminal()
            self._trigger_fatal(1)
            return
        self.fenced = True
        self._fail_sessions_without_terminal()
        self._trigger_fatal(1)

    async def start_command(
        self, exec_request: ExecRequest, lease: Any
    ) -> CommandSession:
        if self.shutting_down:
            raise CommandStartError("shutting_down", "worker is shutting down")
        if self.fenced or not self.runner_available or self._runner is None:
            raise CommandStartError("fenced", "worker is fenced")
        self._next_session_id += 1
        session_id = f"cmd-{self._next_session_id}"
        session = CommandSession(id=session_id, lease=lease)
        self.sessions[session_id] = session
        message = {
            "type": "exec",
            "id": session_id,
            "command": exec_request.command,
            "cwd": os.fspath(exec_request.cwd),
            "env": build_clean_environment(self.config),
            "timeout_seconds": exec_request.timeout_seconds,
            "grace_seconds": self.config.terminate_grace_seconds,
            "verify_timeout_seconds": self.config.cleanup_verify_timeout_seconds,
            "max_output_bytes": self.config.max_output_bytes,
            "test_fail_cleanup_verification": self.config.test_fail_cleanup_verification,
        }
        sent = await self._runner.send(message)
        if not sent:
            if not session.terminal:
                session.runner_lost = True
                session.queue.put_nowait({"type": "__runner_lost__"})
            self._remove_session(session)
            raise CommandStartError("fenced", "worker runner is unavailable")
        return session

    def cancel_command(self, session: CommandSession, reason: str) -> None:
        if (
            session.terminal
            or session.runner_lost
            or session.cancel_requested
            or self._runner is None
        ):
            return
        if session.id not in self.sessions:
            return
        session.cancel_requested = True
        task = asyncio.create_task(
            self._runner.send(
                {"type": "cancel", "id": session.id, "reason": reason}
            )
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def stream_command(self, session: CommandSession):
        loop = asyncio.get_running_loop()
        next_heartbeat: float | None = None
        try:
            while True:
                if next_heartbeat is not None:
                    now = loop.time()
                    if now >= next_heartbeat and not session.terminal:
                        yield encode_event({"type": "heartbeat"})
                        next_heartbeat = loop.time() + self.config.heartbeat_seconds
                        continue
                    timeout = max(0.0, next_heartbeat - loop.time())
                    try:
                        event = await asyncio.wait_for(
                            session.queue.get(), timeout=timeout
                        )
                    except asyncio.TimeoutError:
                        if not session.terminal and not session.runner_lost:
                            yield encode_event({"type": "heartbeat"})
                            next_heartbeat = loop.time() + self.config.heartbeat_seconds
                        continue
                else:
                    event = await session.queue.get()
                event_type = event.get("type")
                if event_type == "__runner_lost__":
                    return
                if event_type == "heartbeat":
                    continue
                yield encode_event(event)
                if event_type == "started":
                    next_heartbeat = loop.time() + self.config.heartbeat_seconds
                if event_type in {"exit", "error"}:
                    return
        finally:
            if not session.terminal and not session.runner_lost:
                self.cancel_command(session, "cancelled")

    async def begin_shutdown(self) -> None:
        if self._shutdown_task is None:
            self._shutdown_task = asyncio.create_task(self._do_shutdown())
        with suppress(asyncio.CancelledError):
            await asyncio.shield(self._shutdown_task)

    async def _do_shutdown(self) -> None:
        self.shutting_down = True
        runner = self._runner
        if runner is None:
            return
        sent = await runner.send({"type": "shutdown"})
        if not sent:
            self._fail_sessions_without_terminal()
            if self.fatal_exit_code is None and self._shutdown_verified is not True:
                self._trigger_fatal(1)
            return
        timeout = max(
            2.0,
            self.config.terminate_grace_seconds
            + self.config.cleanup_verify_timeout_seconds
            + 2.0,
        )
        verified = await runner.wait_shutdown_done(timeout)
        if verified is None:
            self.fenced = True
            self._fail_sessions_without_terminal()
            await runner.kill()
            self._trigger_fatal(1)
        elif not verified:
            self.fenced = True
            self._fail_sessions_without_terminal()
            self._trigger_fatal(1)
        else:
            # Runner has sent every terminal event before shutdown_done; any
            # session still present did not finish cleanly.
            if self.sessions:
                self._fail_sessions_without_terminal()
                self._trigger_fatal(1)

    async def stop(self) -> None:
        await self.begin_shutdown()
        runner = self._runner
        if runner is not None:
            returncode = await runner.close(timeout=3.0)
            if self._shutdown_verified is not True and self.fatal_exit_code is None:
                self._trigger_fatal(1)
            if returncode not in (0, None) and self.fatal_exit_code is None:
                self._trigger_fatal(1)
        if self.sessions:
            self._fail_sessions_without_terminal()
            if self.fatal_exit_code is None:
                self._trigger_fatal(1)
