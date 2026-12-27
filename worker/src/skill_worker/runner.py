from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import sys
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any

from skill_worker.config import ConfigError, RunnerConfig, runner_config_from_env
from skill_worker.execution import build_clean_environment
from skill_worker.hardening import (
    disable_core_dumps_and_tracing,
    enable_no_new_privs,
)
from skill_worker.ipc import MAX_IPC_LINE_BYTES
from skill_worker.process_tree import (
    descendants_excluding_branches,
    live_pids,
    read_process_table,
    reap_direct_zombies,
    set_child_subreaper,
    set_parent_death_signal,
    terminate_descendants,
)
from skill_worker.protocol import MAX_OUTPUT_CHUNK_BYTES, split_output_chunks
from skill_worker.redaction import StreamRedactor
from skill_worker.workspace import check_writable_workspace

SUPERVISOR_LINE_LIMIT = 256 * 1024


def _child_env() -> dict[str, str]:
    return {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "LANG": "C.UTF-8",
    }


def _encode_frame(frame: dict[str, Any]) -> bytes:
    return (
        json.dumps(frame, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        + b"\n"
    )


def _safe_error(message: str) -> None:
    print(f"skill-worker runner: {message}", file=sys.stderr)


@dataclass
class Session:
    id: str
    frame: dict[str, Any]
    redactor: StreamRedactor
    proc: asyncio.subprocess.Process | None = None
    terminal_received: bool = False
    terminal_code: str | None = None
    returncode: int | None = None
    cleanup_verified: bool = False
    pending_cancel: str | None = None
    control_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    heartbeat_task: asyncio.Task[None] | None = None
    removed: bool = False

    async def send_cancel(self, reason: str) -> None:
        async with self.control_lock:
            if self.pending_cancel is None:
                self.pending_cancel = reason
            proc = self.proc
            if proc is None or proc.stdin is None or proc.returncode is not None:
                return
            await self._write_cancel_unlocked(reason)

    async def send_pending_cancel(self) -> None:
        async with self.control_lock:
            proc = self.proc
            if proc is None or proc.stdin is None or proc.returncode is not None:
                return
            if self.pending_cancel is not None:
                await self._write_cancel_unlocked(self.pending_cancel)

    async def _write_cancel_unlocked(self, reason: str) -> None:
        proc = self.proc
        if proc is None or proc.stdin is None:
            return
        try:
            proc.stdin.write(_encode_frame({"type": "cancel", "reason": reason}))
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


class CommandRunner:
    def __init__(
        self,
        config: RunnerConfig,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        self.config = config
        self._reader = reader
        self._writer = writer
        self._write_lock = asyncio.Lock()
        self.sessions: dict[str, Session] = {}
        self.fenced = False
        self.shutting_down = False
        self.workspace_writable = True
        self.workspace_errors: list[str] = []
        self._fence_task: asyncio.Task[None] | None = None
        self._last_fence_verified: bool | None = None
        self._shutdown_task: asyncio.Task[None] | None = None
        self._exit_event = asyncio.Event()
        self._exit_code = 0
        self._spawning = 0
        self._background_tasks: set[asyncio.Task[Any]] = set()

    async def send(self, frame: dict[str, Any]) -> bool:
        if self._writer.is_closing():
            return False
        data = _encode_frame(frame)
        async with self._write_lock:
            try:
                self._writer.write(data)
                await self._writer.drain()
                return True
            except (BrokenPipeError, ConnectionResetError, OSError):
                return False

    def _finish(self, exit_code: int) -> None:
        if self._exit_code == 0 and exit_code != 0:
            self._exit_code = exit_code
        self._exit_event.set()

    def _remove_session(self, session: Session) -> None:
        if session.removed:
            return
        session.removed = True
        self.sessions.pop(session.id, None)
        if session.heartbeat_task is not None and not session.heartbeat_task.done():
            session.heartbeat_task.cancel()

    def _protected_supervisor_pids(self) -> frozenset[int]:
        return frozenset(
            session.proc.pid
            for session in self.sessions.values()
            if session.proc is not None
        )

    async def run(self) -> int:
        self.workspace_errors = check_writable_workspace(
            self.config.workspace_root, self.config.home_dir
        )
        self.workspace_writable = not self.workspace_errors
        if not self.workspace_writable:
            _safe_error(
                "workspace is not writable: " + ", ".join(self.workspace_errors)
            )
        await self.send(
            {
                "type": "ready",
                "workspace_writable": self.workspace_writable,
                "workspace_errors": self.workspace_errors,
            }
        )
        loop = asyncio.get_running_loop()
        for signum in (signal.SIGTERM, signal.SIGINT):
            with suppress(NotImplementedError):
                loop.add_signal_handler(
                    signum,
                    lambda: self._spawn_background(self._handle_server_lost()),
                )
        reader_task = asyncio.create_task(self._read_server_loop())
        monitor_task = asyncio.create_task(self._stray_monitor())
        try:
            await self._exit_event.wait()
        finally:
            monitor_task.cancel()
            with suppress(asyncio.CancelledError):
                await monitor_task
            reader_task.cancel()
            with suppress(asyncio.CancelledError):
                await reader_task
            for task in list(self._background_tasks):
                if not task.done():
                    task.cancel()
            if self._background_tasks:
                await asyncio.gather(*self._background_tasks, return_exceptions=True)
            self._writer.close()
            with suppress(Exception):
                await self._writer.wait_closed()
        return self._exit_code

    def _spawn_background(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _read_server_loop(self) -> None:
        while True:
            try:
                raw_line = await self._reader.readline()
            except (ConnectionError, OSError, ValueError):
                raw_line = b""
            if not raw_line or len(raw_line) > MAX_IPC_LINE_BYTES:
                await self._handle_server_lost()
                return
            try:
                frame = json.loads(raw_line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(frame, dict):
                continue
            frame_type = frame.get("type")
            if frame_type == "exec":
                await self._receive_exec(frame)
            elif frame_type == "cancel":
                command_id = frame.get("id")
                session = (
                    self.sessions.get(command_id)
                    if isinstance(command_id, str)
                    else None
                )
                if session is not None:
                    reason = frame.get("reason")
                    if not isinstance(reason, str):
                        reason = "cancelled"
                    await session.send_cancel(reason)
            elif frame_type == "fence":
                if not self.shutting_down and self._fence_task is None:
                    reason = frame.get("reason")
                    if not isinstance(reason, str) or not reason:
                        reason = "fence"
                    self._spawn_background(
                        self._trigger_fence(reason, source=None, fatal=True)
                    )
            elif frame_type == "shutdown":
                if self._shutdown_task is None and not self.shutting_down:
                    self.shutting_down = True
                    self._shutdown_task = asyncio.create_task(
                        self._run_shutdown(send_done=True)
                    )

    async def _handle_server_lost(self) -> None:
        if self._shutdown_task is None:
            self.shutting_down = True
            self._shutdown_task = asyncio.create_task(
                self._run_shutdown(send_done=False)
            )
        with suppress(asyncio.CancelledError, Exception):
            await self._shutdown_task

    async def _receive_exec(self, frame: dict[str, Any]) -> None:
        command_id = frame.get("id")
        if not isinstance(command_id, str) or not command_id:
            return
        if not isinstance(frame.get("command"), str) or not isinstance(
            frame.get("cwd"), str
        ):
            return
        timeout = frame.get("timeout_seconds")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not (0 < timeout < float("inf"))
        ):
            return
        if self.fenced or self.shutting_down or self._fence_task is not None:
            code = "shutting_down" if self.shutting_down else "fenced"
            await self.send(
                {"id": command_id, "type": "error", "code": code, "message": code}
            )
            return
        if not self.workspace_writable:
            await self.send(
                {
                    "id": command_id,
                    "type": "error",
                    "code": "spawn_failed",
                    "message": "worker workspace is not writable",
                }
            )
            return
        if command_id in self.sessions:
            await self.send(
                {
                    "id": command_id,
                    "type": "error",
                    "code": "internal_error",
                    "message": "duplicate command id",
                }
            )
            return
        session = Session(
            id=command_id,
            frame=frame,
            redactor=StreamRedactor(self.config.redaction_secrets),
        )
        self.sessions[command_id] = session
        self._spawn_background(self._run_session(session))

    async def _run_session(self, session: Session) -> None:
        self._spawning += 1
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-I",
                "-u",
                "-m",
                "skill_worker.supervisor",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env=_child_env(),
                limit=SUPERVISOR_LINE_LIMIT,
            )
        except Exception:
            self._remove_session(session)
            await self.send(
                {
                    "id": session.id,
                    "type": "error",
                    "code": "spawn_failed",
                    "message": "failed to start command supervisor",
                }
            )
            return
        finally:
            self._spawning -= 1
        session.proc = proc
        try:
            request = {
                "command": session.frame["command"],
                "cwd": session.frame["cwd"],
                "env": build_clean_environment(self.config),
                "timeout_seconds": float(session.frame["timeout_seconds"]),
                "max_output_bytes": self.config.max_output_bytes,
                "grace_seconds": self.config.terminate_grace_seconds,
                "verify_timeout_seconds": self.config.cleanup_verify_timeout_seconds,
                "test_fail_cleanup_verification": self.config.test_fail_cleanup_verification,
            }
            if proc.stdin is not None:
                try:
                    proc.stdin.write(_encode_frame(request))
                    await proc.stdin.drain()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
            await session.send_pending_cancel()

            read_task = asyncio.create_task(self._read_supervisor_events(session))
            returncode = await proc.wait()
            session.returncode = returncode
            if not read_task.done():
                try:
                    await asyncio.wait_for(asyncio.shield(read_task), timeout=1.0)
                except asyncio.TimeoutError:
                    read_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await read_task
            else:
                with suppress(Exception):
                    await read_task
            if proc.stdin is not None:
                with suppress(Exception):
                    proc.stdin.close()

            self._remove_session(session)
            if session.terminal_received:
                session.cleanup_verified = returncode == 0
                if not session.cleanup_verified:
                    reason = (
                        "cleanup_failed"
                        if session.terminal_code == "cleanup_failed"
                        else "supervisor_failure"
                    )
                    await self._trigger_fence(
                        reason, source=None, fatal=True
                    )
            else:
                await self._trigger_fence(
                    "supervisor_failure", source=session, fatal=False
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            self._remove_session(session)
            await self._trigger_fence(
                "supervisor_failure", source=session, fatal=False
            )
        finally:
            self._remove_session(session)
            if session.heartbeat_task is not None:
                with suppress(asyncio.CancelledError, Exception):
                    await session.heartbeat_task
            if session.proc is not None and session.proc.returncode is None:
                with suppress(ProcessLookupError):
                    session.proc.kill()

    async def _emit_output(self, session: Session, text: str) -> None:
        for piece in split_output_chunks(text, MAX_OUTPUT_CHUNK_BYTES):
            await self.send({"id": session.id, "type": "output", "data": piece})

    async def _read_supervisor_events(self, session: Session) -> None:
        proc = session.proc
        if proc is None or proc.stdout is None:
            return
        while True:
            try:
                raw_line = await proc.stdout.readline()
            except (ConnectionError, OSError, ValueError):
                return
            if not raw_line:
                return
            try:
                event = json.loads(raw_line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                continue
            event_type = event["type"]
            if event_type == "output":
                data = event.get("data")
                if isinstance(data, str):
                    redacted = session.redactor.feed(data)
                    if redacted:
                        await self._emit_output(session, redacted)
                continue
            if event_type == "started":
                await self.send({"id": session.id, "type": "started"})
                if (
                    session.heartbeat_task is None
                    and self.config.heartbeat_seconds > 0
                ):
                    session.heartbeat_task = asyncio.create_task(
                        self._heartbeat_loop(session)
                    )
                continue
            if event_type in {"exit", "error"}:
                tail = session.redactor.flush()
                if tail:
                    await self._emit_output(session, tail)
                if not session.terminal_received:
                    session.terminal_received = True
                    if event_type == "error":
                        code = event.get("code")
                        session.terminal_code = code if isinstance(code, str) else None
                if event_type == "exit":
                    exit_code = event.get("exit_code")
                    if not isinstance(exit_code, int) or isinstance(exit_code, bool):
                        continue
                    await self.send(
                        {"id": session.id, "type": "exit", "exit_code": exit_code}
                    )
                else:
                    code = event.get("code")
                    message = event.get("message")
                    if not isinstance(code, str) or not isinstance(message, str):
                        continue
                    await self.send(
                        {
                            "id": session.id,
                            "type": "error",
                            "code": code,
                            "message": message,
                        }
                    )
                if session.heartbeat_task is not None and not session.heartbeat_task.done():
                    session.heartbeat_task.cancel()

    async def _heartbeat_loop(self, session: Session) -> None:
        try:
            while not session.removed and not session.terminal_received:
                await asyncio.sleep(self.config.heartbeat_seconds)
                if session.removed or session.terminal_received:
                    return
                await self.send({"id": session.id, "type": "heartbeat"})
        except asyncio.CancelledError:
            raise

    async def _send_source_terminal(self, session: Session, verified: bool) -> None:
        tail = session.redactor.flush()
        if tail:
            await self._emit_output(session, tail)
        await self.send(
            {
                "id": session.id,
                "type": "error",
                "code": "cleanup_failed",
                "message": (
                    "command supervisor failed; cleanup verified"
                    if verified
                    else "command supervisor failed; cleanup could not be verified"
                ),
            }
        )

    async def _terminate_stray(
        self, protected: frozenset[int], *, grace_seconds: float | None = None
    ) -> bool:
        if grace_seconds is None:
            grace_seconds = self.config.terminate_grace_seconds
        return await terminate_descendants(
            os.getpid(),
            grace_seconds=grace_seconds,
            verify_timeout_seconds=self.config.cleanup_verify_timeout_seconds,
            protected_roots=protected,
        )

    async def _wait_sessions_empty(self, deadline: float) -> bool:
        loop = asyncio.get_running_loop()
        while self.sessions and loop.time() < deadline:
            await asyncio.sleep(0.02)
        return not self.sessions

    async def _trigger_fence(
        self, reason: str, *, source: Session | None, fatal: bool
    ) -> None:
        if self.shutting_down:
            return
        if self._fence_task is None:
            self.fenced = True
            self._fence_task = asyncio.create_task(
                self._run_fence(reason, source=source, fatal=fatal)
            )
            task = self._fence_task
        else:
            task = self._fence_task
            if source is not None:
                with suppress(asyncio.CancelledError, Exception):
                    await task
                if not self.shutting_down and not self._exit_event.is_set():
                    await self._send_source_terminal(
                        source, self._last_fence_verified is True
                    )
                return
        with suppress(asyncio.CancelledError, Exception):
            await task

    async def _run_fence(
        self, reason: str, *, source: Session | None, fatal: bool
    ) -> None:
        loop = asyncio.get_running_loop()
        self.fenced = True
        await self.send({"type": "fence", "phase": "started", "reason": reason})

        active_sessions = list(self.sessions.values())
        protected = self._protected_supervisor_pids()
        for session in active_sessions:
            await session.send_cancel("fence")

        stray_task = asyncio.create_task(self._terminate_stray(protected))
        deadline = loop.time() + max(
            0.5,
            self.config.terminate_grace_seconds
            + self.config.cleanup_verify_timeout_seconds
            + 1.0,
        )
        sessions_cleared = await self._wait_sessions_empty(deadline)
        forced = False
        if not sessions_cleared:
            forced = True
            for session in list(self.sessions.values()):
                proc = session.proc
                if proc is not None and proc.returncode is None:
                    with suppress(ProcessLookupError):
                        proc.kill()
            await self._wait_sessions_empty(loop.time() + 1.0)

        try:
            stray_ok = await stray_task
        except Exception:
            stray_ok = False

        global_ok = await self._terminate_stray(
            frozenset(),
            grace_seconds=0.0 if not forced else self.config.terminate_grace_seconds,
        )
        verified = (
            not fatal
            and not forced
            and sessions_cleared
            and stray_ok
            and global_ok
        )
        self._last_fence_verified = verified

        if source is not None and not fatal:
            await self._send_source_terminal(source, verified)

        if verified:
            self.fenced = False
            await self.send(
                {"type": "fence", "phase": "verified", "reason": reason}
            )
            self._fence_task = None
        else:
            self.fenced = True
            await self.send(
                {"type": "fence", "phase": "unverified", "reason": reason}
            )
            self._finish(3)

    async def _run_shutdown(self, *, send_done: bool) -> None:
        loop = asyncio.get_running_loop()
        self.shutting_down = True
        active_sessions = list(self.sessions.values())
        protected = self._protected_supervisor_pids()
        for session in active_sessions:
            await session.send_cancel("shutdown")

        stray_task = asyncio.create_task(self._terminate_stray(protected))
        deadline = loop.time() + max(
            0.5,
            self.config.terminate_grace_seconds
            + self.config.cleanup_verify_timeout_seconds
            + 1.0,
        )
        sessions_cleared = await self._wait_sessions_empty(deadline)
        forced = False
        if not sessions_cleared:
            forced = True
            for session in list(self.sessions.values()):
                proc = session.proc
                if proc is not None and proc.returncode is None:
                    with suppress(ProcessLookupError):
                        proc.kill()
            await self._wait_sessions_empty(loop.time() + 1.0)

        try:
            stray_ok = await stray_task
        except Exception:
            stray_ok = False
        global_ok = await self._terminate_stray(
            frozenset(),
            grace_seconds=0.0 if not forced else self.config.terminate_grace_seconds,
        )
        verified = sessions_cleared and not forced and stray_ok and global_ok
        if send_done:
            await self.send({"type": "shutdown_done", "verified": verified})
        self._finish(0 if verified else 3)

    async def _stray_monitor(self) -> None:
        while True:
            await asyncio.sleep(0.2)
            if (
                self.fenced
                or self.shutting_down
                or self._fence_task is not None
                or self._spawning > 0
            ):
                continue
            protected = self._protected_supervisor_pids()
            table = read_process_table()
            reap_direct_zombies(os.getpid(), table, exclude=protected)
            descendants = descendants_excluding_branches(
                os.getpid(), protected, table
            )
            live = live_pids(descendants, table)
            if live:
                await self._trigger_fence(
                    "stray_process", source=None, fatal=False
                )


async def _run_runner(config: RunnerConfig) -> int:
    if config.ipc_fd is None:
        raise ConfigError("WORKER_IPC_FD is required for the runner")
    sock = socket.socket(fileno=config.ipc_fd)
    sock.setblocking(False)
    reader, writer = await asyncio.open_unix_connection(
        sock=sock, limit=MAX_IPC_LINE_BYTES
    )
    runner = CommandRunner(config, reader, writer)
    return await runner.run()


def main() -> None:
    try:
        config = runner_config_from_env()
        if "--test-fail-cleanup-verification" in sys.argv[1:]:
            from dataclasses import replace

            config = replace(config, test_fail_cleanup_verification=True)
        enable_no_new_privs()
        disable_core_dumps_and_tracing()
        set_child_subreaper()
        set_parent_death_signal(signal.SIGTERM)
        exit_code = asyncio.run(_run_runner(config))
    except ConfigError as exc:
        _safe_error(str(exc))
        raise SystemExit(2) from exc
    except Exception:
        _safe_error("failed to run command runner")
        raise SystemExit(2)
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
