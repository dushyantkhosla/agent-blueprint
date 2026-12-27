from __future__ import annotations

import asyncio
import hmac
import socket
import subprocess
import sys
import time
from collections import deque
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.requests import ClientDisconnect

from skill_worker.config import (
    ConfigError,
    RunnerConfig,
    WorkerConfig,
    config_from_env,
    runner_config_from_env,
    runner_env_from_config,
)
from skill_worker.hardening import (
    disable_core_dumps_and_tracing,
    enable_no_new_privs,
)
from skill_worker.ipc import CommandControl, RunnerClient
from skill_worker.lease import check_lease
from skill_worker.protocol import (
    MAX_BODY_BYTES,
    RequestError,
    encode_event,
    output_event_lines,
    take_utf8_prefix,
    validate_exec_payload,
)
from skill_worker.redaction import StreamRedactor


def error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
    )


def runtime_shutdown_budget(config: WorkerConfig | RunnerConfig) -> float:
    """Bound graceful HTTP draining by the configured cleanup/verify budget."""
    return max(
        2.0,
        float(config.terminate_grace_seconds)
        + float(config.cleanup_verify_timeout_seconds)
        + 2.0,
    )


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization")
    if not header:
        return None
    scheme, sep, credentials = header.partition(" ")
    if not sep or scheme.lower() != "bearer" or not credentials:
        return None
    return credentials


def _authorized(request: Request, expected_token: str) -> bool:
    provided = _bearer_token(request)
    if provided is None:
        return False
    return hmac.compare_digest(
        provided.encode("utf-8"), expected_token.encode("utf-8")
    )


async def _acquire_slot(semaphore: asyncio.Semaphore, timeout: float) -> bool:
    if timeout <= 0:
        if semaphore.locked():
            return False
        await semaphore.acquire()
        return True
    try:
        await asyncio.wait_for(semaphore.acquire(), timeout=timeout)
        return True
    except asyncio.TimeoutError:
        return False


async def _read_limited_body(request: Request) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length)
        except ValueError:
            declared = None
        if declared is not None and declared > MAX_BODY_BYTES:
            raise RequestError(413, "request_too_large", "request body exceeds 64 KiB")
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_BODY_BYTES:
            raise RequestError(413, "request_too_large", "request body exceeds 64 KiB")
        chunks.append(chunk)
    return b"".join(chunks)


class SlotLease:
    def __init__(self, semaphore: asyncio.Semaphore) -> None:
        self._semaphore = semaphore
        self._released = False

    def release(self) -> None:
        if not self._released:
            self._released = True
            self._semaphore.release()


class _CloseOnceIterator:
    """Async iterator wrapper that closes its source at most once."""

    def __init__(self, inner: AsyncIterator[dict[str, Any]]) -> None:
        self._inner = inner
        self._closed = False

    def __aiter__(self) -> "_CloseOnceIterator":
        return self

    async def __anext__(self) -> dict[str, Any]:
        return await self._inner.__anext__()

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        close = getattr(self._inner, "aclose", None)
        if close is not None:
            with suppress(asyncio.CancelledError, Exception):
                await close()


class _SendAborted(Exception):
    """Response send was abandoned because worker shutdown is pending."""


def _contains_send_aborted(exc: BaseException) -> bool:
    if isinstance(exc, _SendAborted):
        return True
    if isinstance(exc, BaseExceptionGroup):
        return any(_contains_send_aborted(item) for item in exc.exceptions)
    return False


class CommandStreamingResponse(StreamingResponse):
    """Streaming NDJSON response that owns a concurrency slot until cleanup."""

    SHUTDOWN_SEND_GRACE_SECONDS = 1.0

    def __init__(
        self,
        content: AsyncIterator[bytes],
        lease: SlotLease,
        *,
        stop_event: asyncio.Event | None = None,
        response_send_timeout_seconds: float = 30.0,
        on_close: Callable[[], Any] | None = None,
        **kwargs,
    ) -> None:
        super().__init__(content, **kwargs)
        self._lease = lease
        self._stop_event = stop_event
        self._response_send_timeout_seconds = response_send_timeout_seconds
        self._on_close = on_close

    async def _abort_send(self, send_task: asyncio.Task[None]) -> None:
        if not send_task.done():
            send_task.cancel()
        # Always await/retrieve even an already-completed task so its
        # exception cannot be reported as "never retrieved".
        with suppress(asyncio.CancelledError, Exception):
            await send_task

    async def _send_with_bounds(self, send, message) -> None:
        send_task = asyncio.create_task(send(message))
        stop_task = (
            asyncio.create_task(self._stop_event.wait())
            if self._stop_event is not None
            else None
        )
        try:
            if stop_task is None:
                try:
                    await asyncio.wait_for(
                        asyncio.shield(send_task),
                        timeout=self._response_send_timeout_seconds,
                    )
                    return
                except asyncio.TimeoutError:
                    await self._abort_send(send_task)
                    raise _SendAborted()
            done, _ = await asyncio.wait(
                {send_task, stop_task},
                timeout=self._response_send_timeout_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if send_task in done:
                await send_task
                return
            if stop_task in done:
                # Shutdown was requested while this send is pending (for
                # example a stalled reader). Give the write a short bounded
                # drain grace, then abandon the connection.
                try:
                    await asyncio.wait_for(
                        asyncio.shield(send_task),
                        timeout=self.SHUTDOWN_SEND_GRACE_SECONDS,
                    )
                    return
                except asyncio.TimeoutError:
                    await self._abort_send(send_task)
                    raise _SendAborted()
            # Normal (non-shutdown) stalled reader: bounded drain timeout.
            await self._abort_send(send_task)
            raise _SendAborted()
        except asyncio.CancelledError:
            await self._abort_send(send_task)
            raise
        finally:
            if stop_task is not None:
                if not stop_task.done():
                    stop_task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await stop_task

    async def __call__(self, scope, receive, send) -> None:
        async def guarded_send(message):
            await self._send_with_bounds(send, message)

        try:
            await super().__call__(scope, receive, guarded_send)
        except BaseException as exc:
            if not _contains_send_aborted(exc):
                raise
        finally:
            try:
                close = getattr(self.body_iterator, "aclose", None)
                if close is not None:
                    with suppress(asyncio.CancelledError, Exception):
                        await close()
            finally:
                try:
                    if self._on_close is not None:
                        with suppress(asyncio.CancelledError, Exception):
                            await self._on_close()
                finally:
                    self._lease.release()


async def _wait_for_http_disconnect(receive) -> None:
    try:
        while True:
            message = await receive()
            if not isinstance(message, dict):
                return
            if message.get("type") == "http.disconnect":
                return
    except asyncio.CancelledError:
        raise
    except Exception:
        # A failed receive means the client connection is gone.
        return


class CommandResponsePump:
    """Consume runner events independently of HTTP backpressure.

    Applies final output redaction and the output cap in a background task,
    buffering only bounded, already-redacted output until the HTTP response
    reads it. Stalled HTTP clients therefore cannot grow the runner IPC queue
    or keep a high-volume command alive past its output limit.
    """

    HEARTBEAT_LINE = encode_event({"type": "heartbeat"})
    INTERNAL_ERROR_LINE = encode_event(
        {
            "type": "error",
            "code": "internal_error",
            "message": "internal worker error",
        }
    )

    def __init__(
        self,
        config: WorkerConfig,
        *,
        events: _CloseOnceIterator | None,
        first_event: dict[str, Any] | None,
        prefetch_error: bool,
        control: CommandControl,
        lease: SlotLease,
    ) -> None:
        self._config = config
        self._events = events
        self._first_event = first_event
        self._prefetch_error = prefetch_error
        self._control = control
        self._lease = lease
        self._items: deque[bytes | str] = deque()
        self._pending_output: list[str] = []
        self._pending_output_bytes = 0
        self._wake = asyncio.Event()
        self._done = False
        self._closed = False
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    def _flush_output(self) -> None:
        if not self._pending_output:
            return
        self._items.append("".join(self._pending_output))
        self._pending_output.clear()
        self._pending_output_bytes = 0
        self._wake.set()

    def _append_line(self, line: bytes) -> None:
        self._flush_output()
        if line == self.HEARTBEAT_LINE and self._items and self._items[-1] == line:
            return
        self._items.append(line)
        self._wake.set()

    def _append_output(self, text: str) -> None:
        if not text:
            return
        self._pending_output.append(text)
        self._pending_output_bytes += len(text)
        if len(self._pending_output) >= 256 or self._pending_output_bytes >= 32 * 1024:
            self._flush_output()
        else:
            self._wake.set()

    def _finish(self) -> None:
        self._flush_output()
        self._done = True
        self._wake.set()

    async def _next_item(self) -> bytes | str | None:
        while True:
            self._flush_output()
            if self._items:
                return self._items.popleft()
            if self._done:
                return None
            self._wake.clear()
            await self._wake.wait()

    async def _run(self) -> None:
        token_redactor = StreamRedactor([self._config.auth_token])
        output_bytes = 0
        output_limited = False
        terminal_sent = False

        async def emit_text(text: str) -> None:
            nonlocal output_bytes, output_limited
            if not text or output_limited:
                return
            encoded_size = len(text.encode("utf-8"))
            remaining = self._config.max_output_bytes - output_bytes
            if encoded_size <= remaining:
                output_bytes += encoded_size
                self._append_output(text)
                return
            prefix = take_utf8_prefix(text, remaining)
            output_bytes += len(prefix.encode("utf-8"))
            output_limited = True
            await self._control.cancel("output_limit")
            self._append_output(prefix)

        async def handle_event(event: dict[str, Any]) -> None:
            nonlocal terminal_sent
            event_type = event.get("type")
            if event_type == "output":
                data = event.get("data")
                if not isinstance(data, str) or output_limited:
                    return
                await emit_text(token_redactor.feed(data))
                return
            if event_type in {"exit", "error"}:
                if output_limited:
                    token_redactor.flush()
                else:
                    await emit_text(token_redactor.flush())
                terminal_event = event
                if output_limited and not (
                    event_type == "error" and event.get("code") == "cleanup_failed"
                ):
                    terminal_event = {
                        "type": "error",
                        "code": "output_limit",
                        "message": "command output exceeded limit",
                    }
                self._append_line(encode_event(terminal_event))
                terminal_sent = True
                return
            if event_type in {"started", "heartbeat"}:
                self._append_line(encode_event(event))

        try:
            if self._prefetch_error:
                terminal_sent = True
                self._append_line(self.INTERNAL_ERROR_LINE)
                return
            if self._first_event is not None:
                await handle_event(self._first_event)
                if terminal_sent:
                    return
            if self._events is not None:
                async for raw_event in self._events:
                    if not isinstance(raw_event, dict):
                        continue
                    await handle_event(raw_event)
                    if terminal_sent:
                        return
            # Stream ended without a terminal event: the runner/connection was
            # lost, so the caller must treat the outcome as uncertain. Do not
            # synthesize a terminal event and do not leak a partially buffered
            # secret prefix.
        except asyncio.CancelledError:
            raise
        except Exception:
            if not terminal_sent:
                terminal_sent = True
                self._append_line(self.INTERNAL_ERROR_LINE)
        finally:
            try:
                if self._events is not None:
                    with suppress(asyncio.CancelledError, Exception):
                        await self._events.aclose()
            finally:
                self._finish()

    async def stream(self) -> AsyncIterator[bytes]:
        try:
            while True:
                item = await self._next_item()
                if item is None:
                    return
                if isinstance(item, str):
                    for line in output_event_lines(item):
                        yield line
                else:
                    yield item
        finally:
            await self.aclose()

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        task = self._task
        if task is not None and not task.done():
            task.cancel()
        if task is not None:
            with suppress(asyncio.CancelledError, Exception):
                await task
        if self._events is not None:
            with suppress(asyncio.CancelledError, Exception):
                await self._events.aclose()
        self._pending_output.clear()
        self._pending_output_bytes = 0
        self._items.clear()
        self._lease.release()

class WorkerRuntime:
    """Worker lifecycle flags, fencing, shutdown and runner supervision."""

    def __init__(self, *, on_fatal: Callable[[int], None] | None = None) -> None:
        self.fenced = False
        self.shutting_down = False
        self.fatal_exit_code: int | None = None
        self.on_fatal = on_fatal
        self.runner = RunnerClient(
            on_disconnected=self._runner_disconnected,
            on_fence=self._on_fence,
            on_shutdown_done=self._on_shutdown_done,
        )
        self._runner_process: subprocess.Popen[bytes] | None = None
        self._shutdown_task: asyncio.Task[None] | None = None
        self._shutdown_verified: bool | None = None
        self._fatal_notified = False
        self._shutdown_timeout = 10.0
        self.stop_event = asyncio.Event()
        self._lease_path: Path | None = None
        self._lease_max_age_seconds = 10.0
        self._lease_lost = False
        self._lease_loss_task: asyncio.Task[None] | None = None
        self._last_lease_sequence: int | None = None
        self._last_lease_timestamp: float | None = None
        self._lease_recovery_timeout = 30.0
        self._fence_settled = asyncio.Event()

    def _trigger_fatal(self, code: int) -> None:
        if self.fatal_exit_code is None:
            self.fatal_exit_code = code
        self.fenced = True
        self.stop_event.set()
        if not self._fatal_notified:
            self._fatal_notified = True
            if self.on_fatal is not None:
                with suppress(Exception):
                    self.on_fatal(code)

    @property
    def workspace_writable(self) -> bool:
        return self.runner.workspace_writable

    def lease_ready(self) -> bool:
        if self._lease_path is None:
            return True
        if self._lease_lost:
            return False
        status = check_lease(self._lease_path, self._lease_max_age_seconds)
        if not status.fresh:
            return False
        if self._last_lease_sequence is not None:
            # A firewall restart resets its counter to 1 and writes a fresh
            # timestamp; treat any rollback or same-counter rewrite as lease
            # loss so the worker exits and rejoins the current firewall
            # network namespace even if the restart was faster than polling.
            if status.sequence < self._last_lease_sequence:
                return False
            if (
                status.sequence == self._last_lease_sequence
                and status.timestamp != self._last_lease_timestamp
            ):
                return False
        self._last_lease_sequence = status.sequence
        self._last_lease_timestamp = status.timestamp
        return True

    def note_lease_unavailable(self) -> None:
        if self.shutting_down or self.fatal_exit_code is not None:
            return
        self._lease_lost = True
        self.fenced = True
        if self._lease_loss_task is None:
            self._lease_loss_task = asyncio.create_task(
                self._fence_for_lease_loss()
            )

    async def _wait_for_restarted_firewall_lease(
        self,
        *,
        previous_sequence: int | None,
        previous_timestamp: float | None,
    ) -> None:
        """Wait for a fresh lease written by a restarted firewall.

        The worker must exit for Docker to restart it into the current firewall
        network namespace, but exiting while Docker is still restarting the
        firewall makes the worker start fail with "cannot join network
        namespace ... is restarting" and Docker does not retry that failed
        start. Waiting for the firewall to publish a *new* fresh lease first
        ensures the firewall container is running before this process exits.
        The process stays fenced the whole time.
        """
        if self._lease_path is None:
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._lease_recovery_timeout
        while True:
            status = check_lease(self._lease_path, self._lease_max_age_seconds)
            if status.fresh and (
                status.sequence != previous_sequence
                or status.timestamp != previous_timestamp
            ):
                return
            remaining = deadline - loop.time()
            if remaining <= 0:
                return
            await asyncio.sleep(min(0.05, remaining))

    async def _fence_for_lease_loss(self) -> None:
        try:
            print(
                "skill-worker: firewall lease lost; fencing worker",
                file=sys.stderr,
            )
            previous_sequence = self._last_lease_sequence
            previous_timestamp = self._last_lease_timestamp
            self._fence_settled.clear()
            try:
                await self.runner.send_fence("firewall_lease_lost")
            except Exception:
                self._fence_settled.set()
            # Wait for the runner to finish cleanup verification (or die) so
            # command trees are cleaned before the container exits. The runner
            # intentionally reports this fence as fatal/unverified; hold the
            # process exit until the restarted firewall is up instead.
            try:
                await asyncio.wait_for(
                    self._fence_settled.wait(),
                    timeout=max(0.1, self._shutdown_timeout + 2.0),
                )
            except asyncio.TimeoutError:
                pass
            await self._wait_for_restarted_firewall_lease(
                previous_sequence=previous_sequence,
                previous_timestamp=previous_timestamp,
            )
            if self.fatal_exit_code is None:
                self._trigger_fatal(1)
        except asyncio.CancelledError:
            raise

    def _runner_disconnected(self) -> None:
        self._fence_settled.set()
        if self.shutting_down:
            return
        self.fenced = True
        if self._lease_lost:
            # The lease-loss task coordinates when to exit after a fresh lease
            # from the restarted firewall appears.
            return
        self._trigger_fatal(1)

    def _on_fence(self, phase: str, reason: str) -> None:
        if phase == "started":
            self.fenced = True
        elif phase == "verified":
            self._fence_settled.set()
            if (
                not self.shutting_down
                and self.fatal_exit_code is None
                and not self._lease_lost
            ):
                self.fenced = False
        elif phase == "unverified":
            self.fenced = True
            self._fence_settled.set()
            if not self._lease_lost:
                self._trigger_fatal(1)

    def _on_shutdown_done(self, verified: bool) -> None:
        self._shutdown_verified = verified
        if not verified:
            self.fenced = True
            self._trigger_fatal(1)

    async def start(
        self,
        config: WorkerConfig,
        runner_config: RunnerConfig | None = None,
    ) -> None:
        self._lease_path = config.firewall_lease_path
        self._lease_max_age_seconds = config.firewall_lease_max_age_seconds
        self._lease_recovery_timeout = config.firewall_startup_timeout_seconds
        effective_runner_config = runner_config or RunnerConfig(
            workspace_root=config.workspace_root,
            home_dir=config.home_dir,
            max_output_bytes=config.max_output_bytes,
            heartbeat_seconds=config.heartbeat_seconds,
            terminate_grace_seconds=config.terminate_grace_seconds,
            cleanup_verify_timeout_seconds=config.cleanup_verify_timeout_seconds,
            test_fail_cleanup_verification=config.test_fail_cleanup_verification,
            tz=config.tz,
        )
        self._shutdown_timeout = runtime_shutdown_budget(effective_runner_config)
        self.runner.set_cancel_wait_timeout(self._shutdown_timeout)

        if config.ipc_fd is not None:
            sock = socket.socket(fileno=config.ipc_fd)
            try:
                await self.runner.connect_socket(sock)
                await self.runner.wait_ready()
            except Exception:
                await self.runner.close()
                raise
            return

        parent_sock, child_sock = socket.socketpair(
            socket.AF_UNIX, socket.SOCK_STREAM
        )
        env = runner_env_from_config(effective_runner_config)
        env["WORKER_IPC_FD"] = str(child_sock.fileno())
        command = [
            sys.executable,
            "-I",
            "-u",
            "-m",
            "skill_worker.runner",
        ]
        if effective_runner_config.test_fail_cleanup_verification:
            command.append("--test-fail-cleanup-verification")
        try:
            self._runner_process = subprocess.Popen(
                command,
                env=env,
                pass_fds=(child_sock.fileno(),),
                stdin=subprocess.DEVNULL,
                close_fds=True,
            )
        except Exception:
            parent_sock.close()
            child_sock.close()
            raise
        child_sock.close()
        try:
            await self.runner.connect_socket(parent_sock)
            await self.runner.wait_ready()
        except Exception:
            parent_sock.close()
            await self.runner.close()
            await self._stop_local_runner()
            raise

    async def _stop_local_runner(self) -> None:
        process = self._runner_process
        if process is None:
            return
        self._runner_process = None
        try:
            await asyncio.to_thread(process.wait, 3)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                await asyncio.to_thread(process.wait, 2)
            except subprocess.TimeoutExpired:
                process.kill()
                await asyncio.to_thread(process.wait)

    async def begin_shutdown(self) -> None:
        self.stop_event.set()
        if self._shutdown_task is None:
            self._shutdown_task = asyncio.create_task(self._do_shutdown())
        with suppress(asyncio.CancelledError):
            await asyncio.shield(self._shutdown_task)

    async def _do_shutdown(self) -> None:
        self.stop_event.set()
        self.shutting_down = True
        try:
            await self.runner.send_shutdown()
        except Exception:
            if self._shutdown_verified is not True:
                self.fenced = True
                self._trigger_fatal(1)
            return
        verified = await self.runner.wait_shutdown_done(self._shutdown_timeout)
        self._shutdown_verified = verified
        if verified is not True:
            self.fenced = True
            self._trigger_fatal(1)

    async def shutdown(self) -> None:
        self.stop_event.set()
        await self.begin_shutdown()
        if self._lease_loss_task is not None and not self._lease_loss_task.done():
            self._lease_loss_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._lease_loss_task
        await self.runner.close()
        await self._stop_local_runner()


async def wait_for_fresh_lease(config: WorkerConfig) -> bool:
    if config.firewall_lease_path is None:
        return True
    loop = asyncio.get_running_loop()
    deadline = loop.time() + config.firewall_startup_timeout_seconds
    while True:
        if check_lease(
            config.firewall_lease_path,
            config.firewall_lease_max_age_seconds,
        ).fresh:
            return True
        remaining = deadline - loop.time()
        if remaining <= 0:
            return False
        await asyncio.sleep(min(0.05, remaining))


def wait_for_fresh_lease_sync(config: WorkerConfig) -> bool:
    if config.firewall_lease_path is None:
        return True
    deadline = time.monotonic() + config.firewall_startup_timeout_seconds
    while True:
        if check_lease(
            config.firewall_lease_path,
            config.firewall_lease_max_age_seconds,
        ).fresh:
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.05, remaining))


async def _lease_monitor_loop(
    runtime: WorkerRuntime, config: WorkerConfig
) -> None:
    while True:
        await asyncio.sleep(config.firewall_lease_check_interval_seconds)
        if runtime.shutting_down:
            return
        if not runtime.lease_ready():
            runtime.note_lease_unavailable()
            return


def create_app(
    config: WorkerConfig,
    *,
    health_check: Callable[[], bool] | None = None,
    runner_config: RunnerConfig | None = None,
    on_fatal: Callable[[int], None] | None = None,
) -> FastAPI:
    if not isinstance(config, WorkerConfig):
        raise ConfigError("invalid worker configuration")

    readiness = health_check or (lambda: True)
    runtime = WorkerRuntime(on_fatal=on_fatal)
    semaphore = asyncio.Semaphore(config.max_concurrency)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if not await wait_for_fresh_lease(config):
            raise RuntimeError("firewall lease is not fresh")
        await runtime.start(config, runner_config)
        lease_task: asyncio.Task[None] | None = None
        if config.firewall_lease_path is not None:
            lease_task = asyncio.create_task(_lease_monitor_loop(runtime, config))
        try:
            yield
        finally:
            if lease_task is not None:
                lease_task.cancel()
                with suppress(asyncio.CancelledError):
                    await lease_task
            await runtime.shutdown()

    app = FastAPI(
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.config = config
    app.state.runtime = runtime

    @app.get("/healthz")
    async def healthz() -> JSONResponse:
        try:
            healthy = bool(readiness())
        except Exception:
            healthy = False
        lease_ok = runtime.lease_ready()
        if not lease_ok and not runtime.shutting_down:
            runtime.note_lease_unavailable()
        ready = (
            lease_ok
            and not runtime.fenced
            and not runtime.shutting_down
            and runtime.runner.ready
            and runtime.workspace_writable
            and healthy
        )
        if ready:
            return JSONResponse(status_code=200, content={"status": "ok"})
        return JSONResponse(status_code=503, content={"status": "not_ready"})

    @app.post("/exec")
    async def exec_command(request: Request):
        if not _authorized(request, config.auth_token):
            return error_response(
                401, "unauthorized", "missing or invalid bearer token"
            )
        if runtime.shutting_down:
            return error_response(503, "shutting_down", "worker is shutting down")
        if runtime.fenced:
            return error_response(503, "fenced", "worker is fenced")
        if not runtime.lease_ready():
            runtime.note_lease_unavailable()
            return error_response(503, "fenced", "worker is fenced")
        if not runtime.workspace_writable:
            return error_response(
                503, "not_ready", "worker workspace is not writable"
            )

        try:
            raw_body = await _read_limited_body(request)
            exec_request = validate_exec_payload(raw_body, config)
        except ClientDisconnect:
            return Response(status_code=499)
        except RequestError as exc:
            return error_response(exc.status_code, exc.code, exc.message)

        acquired = await _acquire_slot(semaphore, config.queue_timeout_seconds)
        if not acquired:
            return error_response(503, "busy", "worker concurrency limit reached")
        lease = SlotLease(semaphore)
        if runtime.shutting_down:
            lease.release()
            return error_response(503, "shutting_down", "worker is shutting down")
        if runtime.fenced:
            lease.release()
            return error_response(503, "fenced", "worker is fenced")
        if not runtime.lease_ready():
            lease.release()
            runtime.note_lease_unavailable()
            return error_response(503, "fenced", "worker is fenced")
        if not runtime.workspace_writable:
            lease.release()
            return error_response(
                503, "not_ready", "worker workspace is not writable"
            )

        control = CommandControl()
        events: _CloseOnceIterator | None = None
        lease_owned = True
        disconnect_task: asyncio.Task[None] | None = None
        first_task: asyncio.Task[dict[str, Any]] | None = None
        try:
            try:
                disconnected = await request.is_disconnected()
            except Exception:
                disconnected = False
            if disconnected:
                lease.release()
                lease_owned = False
                return Response(status_code=499)
            events = _CloseOnceIterator(
                runtime.runner.execute(exec_request, control=control)
            )
            first_event: dict[str, Any] | None = None
            prefetch_error = False
            disconnect_task = asyncio.create_task(
                _wait_for_http_disconnect(request.receive)
            )
            first_task = asyncio.create_task(anext(events))
            try:
                done, _ = await asyncio.wait(
                    {first_task, disconnect_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
            except BaseException:
                for task in (first_task, disconnect_task):
                    if not task.done():
                        task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await asyncio.gather(
                        first_task, disconnect_task, return_exceptions=True
                    )
                raise
            if disconnect_task in done:
                if not first_task.done():
                    first_task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await first_task
                await events.aclose()
                lease.release()
                lease_owned = False
                return Response(status_code=499)
            disconnect_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await disconnect_task
            try:
                first_event = first_task.result()
            except StopAsyncIteration:
                first_event = None
            except asyncio.CancelledError:
                await events.aclose()
                raise
            except Exception:
                prefetch_error = True
                await events.aclose()
                events = None
            if (
                not prefetch_error
                and first_event is not None
                and first_event.get("type") == "error"
                and first_event.get("code") in {"fenced", "shutting_down"}
            ):
                if events is not None:
                    await events.aclose()
                lease.release()
                lease_owned = False
                code = str(first_event.get("code"))
                message = first_event.get("message")
                return error_response(
                    503,
                    code,
                    message if isinstance(message, str) and message else code,
                )

            pump = CommandResponsePump(
                config,
                events=events,
                first_event=first_event,
                prefetch_error=prefetch_error,
                control=control,
                lease=lease,
            )
            pump.start()
            try:
                response = CommandStreamingResponse(
                    pump.stream(),
                    lease,
                    stop_event=runtime.stop_event,
                    response_send_timeout_seconds=config.response_send_timeout_seconds,
                    on_close=pump.aclose,
                    media_type="application/x-ndjson",
                )
            except BaseException:
                await pump.aclose()
                raise
            lease_owned = False
            return response
        except BaseException:
            if disconnect_task is not None and not disconnect_task.done():
                disconnect_task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await disconnect_task
            if first_task is not None and not first_task.done():
                first_task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await first_task
            if events is not None:
                await events.aclose()
            if lease_owned:
                lease.release()
            raise

    return app


def main() -> None:
    try:
        config = config_from_env()
        runner_config = runner_config_from_env()
    except ConfigError as exc:
        print(f"skill-worker: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc

    try:
        enable_no_new_privs()
        disable_core_dumps_and_tracing()
    except OSError:
        print("skill-worker: failed to apply process hardening", file=sys.stderr)
        raise SystemExit(2)

    if not wait_for_fresh_lease_sync(config):
        print("skill-worker: firewall lease is not fresh", file=sys.stderr)
        raise SystemExit(1)

    import uvicorn

    holder: dict[str, uvicorn.Server] = {}

    def on_fatal(_code: int) -> None:
        server = holder.get("server")
        if server is not None and not server.should_exit:
            server.should_exit = True

    app = create_app(config, runner_config=runner_config, on_fatal=on_fatal)

    class WorkerServer(uvicorn.Server):
        def handle_exit(self, sig, frame) -> None:
            runtime = app.state.runtime
            try:
                asyncio.get_running_loop().create_task(runtime.begin_shutdown())
            except RuntimeError:
                pass
            super().handle_exit(sig, frame)

    server = WorkerServer(
        uvicorn.Config(
            app,
            host=config.host,
            port=config.port,
            access_log=False,
            log_level="warning",
            timeout_graceful_shutdown=runtime_shutdown_budget(runner_config),
        )
    )
    holder["server"] = server
    server.run()
    runtime = app.state.runtime
    if runtime.fatal_exit_code is not None:
        raise SystemExit(runtime.fatal_exit_code)


if __name__ == "__main__":
    main()
