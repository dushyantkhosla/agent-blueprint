from __future__ import annotations

import asyncio
import codecs
import json
import os
import signal
import sys
from contextlib import suppress
from typing import Any

from skill_worker.hardening import (
    disable_core_dumps_and_tracing,
    enable_no_new_privs,
)
from skill_worker.process_tree import (
    set_child_subreaper,
    set_parent_death_signal,
    terminate_descendants,
)
from skill_worker.protocol import (
    MAX_OUTPUT_CHUNK_BYTES,
    encode_event,
    output_event_lines,
)

CANCEL_ERROR_CODES = {
    "timeout": ("timeout", "command timed out"),
    "output_limit": ("output_limit", "command output exceeded limit"),
    "cancelled": ("cancelled", "command was cancelled"),
    "shutdown": ("shutdown", "worker is shutting down"),
    "fence": ("cleanup_failed", "worker fenced; command was terminated"),
}
# Before a command process exists, a fence/shutdown is a definitely-not-started
# rejection (the server turns these codes into HTTP 503). After spawn, the
# existing terminal codes keep the outcome classified as uncertain/no-start.
PRE_START_CANCEL_ERROR_CODES = {
    "shutdown": ("shutting_down", "worker is shutting down"),
    "fence": ("fenced", "worker is fenced"),
}


class CommandSupervisor:
    def __init__(
        self, request: dict[str, Any], *, initial_stdin_bytes: bytes = b""
    ) -> None:
        self.request = request
        self.proc: asyncio.subprocess.Process | None = None
        self.shell_pid: int | None = None
        self.shell_wait_task: asyncio.Task[int] | None = None
        self.output_task: asyncio.Task[None] | None = None
        self.timeout_task: asyncio.Task[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

        self._write_lock = asyncio.Lock()
        self._cancel_reason: str | None = None
        self._cancel_event = asyncio.Event()
        self._stdin_buffer = bytearray(initial_stdin_bytes)
        self._stdin_eof = False
        self._broken_pipe = False

        self._grace_seconds = float(request["grace_seconds"])
        self._verify_timeout_seconds = float(request["verify_timeout_seconds"])
        self._proc_root = str(request.get("proc_root", "/proc"))
        self._test_fail_cleanup = bool(
            request.get("test_fail_cleanup_verification", False)
        )

    def request_cancel(self, reason: str) -> None:
        if self._cancel_reason is None:
            self._cancel_reason = reason
            self._cancel_event.set()

    async def emit(self, event: dict[str, Any]) -> bool:
        if self._broken_pipe:
            return False
        data = encode_event(event)
        async with self._write_lock:
            try:
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
            except (BrokenPipeError, OSError):
                self._broken_pipe = True
                self.request_cancel("shutdown")
                return False
        return True

    async def _emit_output_text(self, text: str) -> None:
        # Output limits are enforced only after credential/token redaction by
        # the runner/server. Truncating raw bytes here could emit a prefix of
        # a secret that the redactors can no longer recognize.
        if not text or self._broken_pipe:
            return
        for line in output_event_lines(text):
            await self._emit_encoded_line(line)

    async def _emit_encoded_line(self, line: bytes) -> bool:
        if self._broken_pipe:
            return False
        async with self._write_lock:
            try:
                sys.stdout.buffer.write(line)
                sys.stdout.buffer.flush()
            except (BrokenPipeError, OSError):
                self._broken_pipe = True
                self.request_cancel("shutdown")
                return False
        return True

    def _stop_stdin_reader(self) -> None:
        if self._stdin_eof:
            return
        self._stdin_eof = True
        if self._loop is not None:
            with suppress(Exception):
                self._loop.remove_reader(0)

    def _consume_control_lines(self) -> None:
        while True:
            newline = self._stdin_buffer.find(b"\n")
            if newline < 0:
                break
            raw_line = bytes(self._stdin_buffer[:newline])
            del self._stdin_buffer[: newline + 1]
            if not raw_line:
                continue
            try:
                message = json.loads(raw_line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if isinstance(message, dict) and message.get("type") == "cancel":
                reason = message.get("reason")
                if not isinstance(reason, str) or reason not in CANCEL_ERROR_CODES:
                    reason = "cancelled"
                self.request_cancel(reason)

    def _drain_stdin(self) -> None:
        while not self._stdin_eof:
            try:
                chunk = os.read(0, 4096)
            except BlockingIOError:
                return
            except OSError:
                self._stop_stdin_reader()
                self.request_cancel("shutdown")
                return
            if not chunk:
                self._stop_stdin_reader()
                self.request_cancel("shutdown")
                return
            self._stdin_buffer.extend(chunk)
            self._consume_control_lines()

    def _on_stdin_readable(self) -> None:
        self._drain_stdin()

    def _consume_buffered_control(self) -> None:
        self._consume_control_lines()

    async def _pump_output(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        try:
            while True:
                chunk = await self.proc.stdout.read(MAX_OUTPUT_CHUNK_BYTES)
                if not chunk:
                    tail = decoder.decode(b"", final=True)
                    if tail:
                        await self._emit_output_text(tail)
                    return
                if self._broken_pipe:
                    continue
                text = decoder.decode(chunk, final=False)
                if text:
                    await self._emit_output_text(text)
        except asyncio.CancelledError:
            raise
        except Exception:
            self.request_cancel("shutdown")

    async def _timeout_loop(self) -> None:
        try:
            await asyncio.sleep(float(self.request["timeout_seconds"]))
            self.request_cancel("timeout")
        except asyncio.CancelledError:
            raise

    async def _cleanup_tree(self) -> bool:
        verified = await terminate_descendants(
            os.getpid(),
            grace_seconds=self._grace_seconds,
            verify_timeout_seconds=self._verify_timeout_seconds,
            exclude_reap=frozenset({self.shell_pid}) if self.shell_pid else frozenset(),
            proc_root=self._proc_root,
        )
        if self.shell_wait_task is not None and not self.shell_wait_task.done():
            try:
                await asyncio.wait_for(
                    asyncio.shield(self.shell_wait_task),
                    timeout=max(
                        0.5,
                        self._grace_seconds + self._verify_timeout_seconds,
                    ),
                )
            except asyncio.TimeoutError:
                verified = False
            except asyncio.CancelledError:
                raise
        if self._test_fail_cleanup:
            return False
        return verified

    async def _finish_output_pump(self) -> None:
        task = self.output_task
        if task is None or task.done():
            return
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=1.0)
        except asyncio.TimeoutError:
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    async def _stop_auxiliary_tasks(self) -> None:
        current = asyncio.current_task()
        for task in (self.timeout_task, self.output_task):
            if task is not None and task is not current and not task.done():
                task.cancel()
        for task in (self.timeout_task, self.output_task):
            if task is not None and task is not current:
                with suppress(asyncio.CancelledError, Exception):
                    await task

    async def run(self) -> int:
        loop = asyncio.get_running_loop()
        self._loop = loop
        os.set_blocking(0, False)
        self._consume_buffered_control()
        self._drain_stdin()
        if self._cancel_reason is not None:
            await self._emit_pre_start_cancel_error(self._cancel_reason)
            return 0
        loop.add_reader(0, self._on_stdin_readable)
        for signum in (signal.SIGTERM, signal.SIGINT):
            with suppress(NotImplementedError):
                loop.add_signal_handler(signum, self.request_cancel, "shutdown")

        try:
            self._drain_stdin()
            if self._cancel_reason is not None:
                await self._emit_pre_start_cancel_error(self._cancel_reason)
                return 0
            try:
                self.proc = await asyncio.create_subprocess_exec(
                    "/bin/bash",
                    "--noprofile",
                    "--norc",
                    "-c",
                    str(self.request["command"]),
                    cwd=str(self.request["cwd"]),
                    env=dict(self.request["env"]),
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                    start_new_session=True,
                )
            except (OSError, ValueError):
                await self.emit(
                    {
                        "type": "error",
                        "code": "spawn_failed",
                        "message": "failed to start command",
                    }
                )
                return 0

            self.shell_pid = self.proc.pid
            self.shell_wait_task = asyncio.create_task(self.proc.wait())
            # Cancellation can arrive while the subprocess is being spawned.
            self._drain_stdin()
            if self._cancel_reason is not None:
                verified = await self._cleanup_tree()
                if not verified:
                    await self.emit(
                        {
                            "type": "error",
                            "code": "cleanup_failed",
                            "message": "failed to verify command cleanup",
                        }
                    )
                    return 3
                await self._emit_cancel_error(self._cancel_reason)
                return 0
            await self.emit({"type": "started"})
            self.output_task = asyncio.create_task(self._pump_output())
            self.timeout_task = asyncio.create_task(self._timeout_loop())

            cancel_waiter = asyncio.create_task(self._cancel_event.wait())
            try:
                while True:
                    if self._cancel_reason is not None or self.shell_wait_task.done():
                        break
                    await asyncio.wait(
                        {self.shell_wait_task, cancel_waiter},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
            finally:
                cancel_waiter.cancel()
                with suppress(asyncio.CancelledError):
                    await cancel_waiter

            if self._cancel_reason is None:
                shell_returncode = await self.shell_wait_task
                verified = await self._cleanup_tree()
                await self._finish_output_pump()
                if not verified:
                    await self.emit(
                        {
                            "type": "error",
                            "code": "cleanup_failed",
                            "message": "failed to verify command cleanup",
                        }
                    )
                    return 3
                if self._cancel_reason == "output_limit":
                    await self._emit_cancel_error("output_limit")
                    return 0
                if self._cancel_reason is not None:
                    await self._emit_cancel_error(self._cancel_reason)
                    return 0
                await self.emit({"type": "exit", "exit_code": shell_returncode})
                return 0

            verified = await self._cleanup_tree()
            await self._finish_output_pump()
            if not verified:
                await self.emit(
                    {
                        "type": "error",
                        "code": "cleanup_failed",
                        "message": "failed to verify command cleanup",
                    }
                )
                return 3
            await self._emit_cancel_error(self._cancel_reason or "internal_error")
            return 0
        finally:
            with suppress(Exception):
                loop.remove_reader(0)
            await self._stop_auxiliary_tasks()

    async def _emit_cancel_error(self, reason: str) -> None:
        code, message = CANCEL_ERROR_CODES.get(
            reason, ("internal_error", "internal worker error")
        )
        await self.emit({"type": "error", "code": code, "message": message})

    async def _emit_pre_start_cancel_error(self, reason: str) -> None:
        code, message = PRE_START_CANCEL_ERROR_CODES.get(
            reason,
            CANCEL_ERROR_CODES.get(reason, ("internal_error", "internal worker error")),
        )
        await self.emit({"type": "error", "code": code, "message": message})


def _read_initial_request(fd: int) -> tuple[bytes, bytes]:
    buffer = bytearray()
    while True:
        chunk = os.read(fd, 4096)
        if not chunk:
            return bytes(buffer), b""
        buffer.extend(chunk)
        index = buffer.find(b"\n")
        if index >= 0:
            return bytes(buffer[:index]), bytes(buffer[index + 1 :])


def main() -> None:
    set_child_subreaper()
    set_parent_death_signal(signal.SIGTERM)
    enable_no_new_privs()
    disable_core_dumps_and_tracing()
    raw_line, leftover = _read_initial_request(0)
    if not raw_line:
        raise SystemExit(2)
    try:
        request = json.loads(raw_line.decode("utf-8"))
        if not isinstance(request, dict):
            raise ValueError("request must be an object")
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise SystemExit(2)

    exit_code = asyncio.run(
        CommandSupervisor(request, initial_stdin_bytes=leftover).run()
    )
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
