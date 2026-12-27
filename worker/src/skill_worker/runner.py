from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import socket
import sys
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any

from skill_worker.process_tree import (
    descendants_excluding_branches,
    live_pids,
    read_process_table,
    reap_direct_zombies,
    set_child_subreaper,
    set_parent_death_signal,
    terminate_descendants,
)

MINIMAL_PROCESS_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
IPC_LINE_LIMIT = 256 * 1024


def _child_env() -> dict[str, str]:
    return {"PATH": MINIMAL_PROCESS_PATH, "LANG": "C.UTF-8"}


def _encode_message(message: dict[str, Any]) -> bytes:
    return (
        json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        + b"\n"
    )


@dataclass
class Session:
    id: str
    request: dict[str, Any]
    proc: asyncio.subprocess.Process | None = None
    terminal_received: bool = False
    terminal_code: str | None = None
    returncode: int | None = None
    cleanup_verified: bool = False
    pending_cancel: str | None = None
    control_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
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
            proc.stdin.write(
                _encode_message({"type": "cancel", "reason": reason})
            )
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


class CommandRunner:
    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        grace_seconds: float,
        verify_timeout_seconds: float,
        proc_root: str = "/proc",
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._read_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._grace_seconds = grace_seconds
        self._verify_timeout_seconds = verify_timeout_seconds
        self._proc_root = proc_root

        self.sessions: dict[str, Session] = {}
        self.fenced = False
        self.shutting_down = False
        self._fence_task: asyncio.Task[None] | None = None
        self._last_fence_verified: bool | None = None
        self._shutdown_task: asyncio.Task[None] | None = None
        self._exit_event = asyncio.Event()
        self._exit_code = 0
        self._spawning = 0

    async def send(self, message: dict[str, Any]) -> bool:
        if self._writer.is_closing():
            return False
        data = _encode_message(message)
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
        if not session.removed:
            session.removed = True
            self.sessions.pop(session.id, None)

    def _protected_supervisor_pids(self) -> frozenset[int]:
        return frozenset(
            session.proc.pid
            for session in self.sessions.values()
            if session.proc is not None
        )

    async def run(self) -> int:
        await self.send({"type": "ready"})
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
            self._writer.close()
            with suppress(Exception):
                await self._writer.wait_closed()
        return self._exit_code

    async def _read_server_loop(self) -> None:
        while True:
            try:
                raw_line = await self._reader.readline()
            except (ConnectionError, OSError):
                raw_line = b""
            if not raw_line:
                await self._handle_server_lost()
                return
            try:
                message = json.loads(raw_line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(message, dict):
                continue
            message_type = message.get("type")
            if message_type == "exec":
                await self._receive_exec(message)
            elif message_type == "cancel":
                session_id = message.get("id")
                session = self.sessions.get(session_id) if isinstance(session_id, str) else None
                if session is not None:
                    reason = message.get("reason")
                    if not isinstance(reason, str):
                        reason = "cancelled"
                    await session.send_cancel(reason)
            elif message_type == "shutdown":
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

    async def _receive_exec(self, message: dict[str, Any]) -> None:
        session_id = message.get("id")
        if not isinstance(session_id, str) or not session_id:
            return
        if self.fenced or self.shutting_down or self._fence_task is not None:
            code = "shutting_down" if self.shutting_down else "fenced"
            await self.send({"type": "rejected", "id": session_id, "code": code})
            return
        if session_id in self.sessions:
            return
        session = Session(id=session_id, request=message)
        self.sessions[session_id] = session
        asyncio.create_task(self._run_session(session))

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
                limit=IPC_LINE_LIMIT,
            )
        except Exception:
            self._spawning -= 1
            self._remove_session(session)
            await self.send(
                {
                    "type": "error",
                    "id": session.id,
                    "code": "spawn_failed",
                    "message": "failed to start command supervisor",
                }
            )
            return
        self._spawning -= 1
        session.proc = proc
        try:
            if proc.stdin is not None:
                try:
                    proc.stdin.write(_encode_message(session.request))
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
                        reason, source_id=None, fatal=True
                    )
            else:
                await self._trigger_fence(
                    "supervisor_failure",
                    source_id=session.id,
                    fatal=False,
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            self._remove_session(session)
            await self._trigger_fence(
                "supervisor_failure", source_id=session.id, fatal=False
            )
        finally:
            if session.proc is not None and session.proc.returncode is None:
                with suppress(ProcessLookupError):
                    session.proc.kill()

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
            if event_type in {"exit", "error"}:
                if not session.terminal_received:
                    session.terminal_received = True
                    if event_type == "error":
                        code = event.get("code")
                        session.terminal_code = code if isinstance(code, str) else None
            forwarded = {"id": session.id, **event}
            await self.send(forwarded)

    async def _terminate_stray(
        self, protected: frozenset[int], *, grace_seconds: float | None = None
    ) -> bool:
        if grace_seconds is None:
            grace_seconds = self._grace_seconds
        return await terminate_descendants(
            os.getpid(),
            grace_seconds=grace_seconds,
            verify_timeout_seconds=self._verify_timeout_seconds,
            protected_roots=protected,
            proc_root=self._proc_root,
        )

    async def _wait_sessions_empty(self, deadline: float) -> bool:
        loop = asyncio.get_running_loop()
        while self.sessions and loop.time() < deadline:
            await asyncio.sleep(0.02)
        return not self.sessions

    async def _trigger_fence(
        self, reason: str, *, source_id: str | None, fatal: bool
    ) -> None:
        if self.shutting_down:
            return
        if self._fence_task is None:
            self.fenced = True
            self._fence_task = asyncio.create_task(
                self._run_fence(reason, source_id=source_id, fatal=fatal)
            )
            task = self._fence_task
        else:
            task = self._fence_task
            if source_id is not None:
                with suppress(asyncio.CancelledError, Exception):
                    await task
                if not self.shutting_down and not self._exit_event.is_set():
                    verified = self._last_fence_verified is True
                    await self.send(
                        {
                            "type": "error",
                            "id": source_id,
                            "code": "cleanup_failed",
                            "message": (
                                "command supervisor failed; cleanup verified"
                                if verified
                                else "command supervisor failed; cleanup could not be verified"
                            ),
                        }
                    )
                return
        with suppress(asyncio.CancelledError, Exception):
            await task

    async def _run_fence(
        self, reason: str, *, source_id: str | None, fatal: bool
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
            0.5, self._grace_seconds + self._verify_timeout_seconds + 1.0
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
            frozenset(), grace_seconds=0.0 if not forced else self._grace_seconds
        )
        verified = (
            not fatal
            and not forced
            and sessions_cleared
            and stray_ok
            and global_ok
        )
        self._last_fence_verified = verified

        if source_id is not None and not fatal:
            await self.send(
                {
                    "type": "error",
                    "id": source_id,
                    "code": "cleanup_failed",
                    "message": (
                        "command supervisor failed; cleanup verified"
                        if verified
                        else "command supervisor failed; cleanup could not be verified"
                    ),
                }
            )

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
            0.5, self._grace_seconds + self._verify_timeout_seconds + 1.0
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
            frozenset(), grace_seconds=0.0 if not forced else self._grace_seconds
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
            table = read_process_table(self._proc_root)
            reap_direct_zombies(os.getpid(), table, exclude=protected)
            descendants = descendants_excluding_branches(
                os.getpid(), protected, table
            )
            live = live_pids(descendants, table)
            if live:
                await self._trigger_fence(
                    "stray_process", source_id=None, fatal=False
                )


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ipc-fd", type=int, required=True)
    parser.add_argument("--grace-seconds", type=float, default=2.0)
    parser.add_argument("--verify-timeout-seconds", type=float, default=5.0)
    parser.add_argument("--proc-root", default="/proc")
    return parser.parse_args(argv)


def main() -> None:
    args = _parse_args(sys.argv[1:])
    set_child_subreaper()
    set_parent_death_signal(signal.SIGTERM)

    sock = socket.socket(fileno=args.ipc_fd)
    sock.setblocking(False)

    async def run() -> int:
        reader, writer = await asyncio.open_connection(
            sock=sock, limit=IPC_LINE_LIMIT
        )
        runner = CommandRunner(
            reader,
            writer,
            grace_seconds=args.grace_seconds,
            verify_timeout_seconds=args.verify_timeout_seconds,
            proc_root=args.proc_root,
        )

        loop = asyncio.get_running_loop()
        for signum in (signal.SIGTERM, signal.SIGINT):
            with suppress(NotImplementedError):
                loop.add_signal_handler(
                    signum,
                    lambda: asyncio.create_task(
                        runner._handle_server_lost()
                    ),
                )
        return await runner.run()

    exit_code = asyncio.run(run())
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
