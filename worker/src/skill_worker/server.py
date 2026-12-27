from __future__ import annotations

import asyncio
import hmac
import socket
import subprocess
import sys
from contextlib import asynccontextmanager, suppress
from typing import AsyncIterator, Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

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
from skill_worker.ipc import RunnerClient
from skill_worker.protocol import (
    MAX_BODY_BYTES,
    ExecRequest,
    RequestError,
    encode_event,
    output_event_lines,
    validate_exec_payload,
)
from skill_worker.redaction import StreamRedactor


def error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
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


class CommandStreamingResponse(StreamingResponse):
    """Streaming NDJSON response that owns a concurrency slot until cleanup."""

    def __init__(
        self,
        content: AsyncIterator[bytes],
        lease: SlotLease,
        **kwargs,
    ) -> None:
        super().__init__(content, **kwargs)
        self._lease = lease

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                close = getattr(self.body_iterator, "aclose", None)
                if close is not None:
                    with suppress(Exception):
                        await close()
            finally:
                self._lease.release()


async def stream_command_response(
    exec_request: ExecRequest,
    config: WorkerConfig,
    runner: RunnerClient,
) -> AsyncIterator[bytes]:
    token_redactor = StreamRedactor([config.auth_token])
    terminal_sent = False
    events = runner.execute(exec_request)
    try:
        async for event in events:
            event_type = event.get("type")
            if event_type == "output":
                data = event.get("data")
                if not isinstance(data, str):
                    continue
                redacted = token_redactor.feed(data)
                for line in output_event_lines(redacted):
                    yield line
                continue
            if event_type in {"exit", "error"}:
                tail = token_redactor.flush()
                for line in output_event_lines(tail):
                    yield line
                terminal_sent = True
                yield encode_event(event)
                return
            if event_type in {"started", "heartbeat"}:
                yield encode_event(event)
                continue
        if not terminal_sent:
            tail = token_redactor.flush()
            for line in output_event_lines(tail):
                yield line
            yield encode_event(
                {
                    "type": "error",
                    "code": "internal_error",
                    "message": "internal worker error",
                }
            )
    except asyncio.CancelledError:
        raise
    except Exception:
        if not terminal_sent:
            yield encode_event(
                {
                    "type": "error",
                    "code": "internal_error",
                    "message": "internal worker error",
                }
            )
    finally:
        with suppress(Exception):
            await events.aclose()


class WorkerRuntime:
    """Mutable worker lifecycle flags shared by runner/fence wiring."""

    def __init__(self) -> None:
        self.fenced = False
        self.shutting_down = False
        self.runner = RunnerClient(on_disconnected=self._runner_disconnected)
        self._runner_process: subprocess.Popen[bytes] | None = None

    def _runner_disconnected(self) -> None:
        if not self.shutting_down:
            self.fenced = True

    async def start(
        self,
        config: WorkerConfig,
        runner_config: RunnerConfig | None = None,
    ) -> None:
        if config.ipc_fd is not None:
            sock = socket.socket(fileno=config.ipc_fd)
            try:
                await self.runner.connect_socket(sock)
                await self.runner.wait_ready()
            except Exception:
                await self.runner.close()
                raise
            return

        effective_runner_config = runner_config or RunnerConfig(
            workspace_root=config.workspace_root,
            home_dir=config.home_dir,
            max_output_bytes=config.max_output_bytes,
            heartbeat_seconds=config.heartbeat_seconds,
            terminate_grace_seconds=config.terminate_grace_seconds,
            tz=config.tz,
        )
        parent_sock, child_sock = socket.socketpair(
            socket.AF_UNIX, socket.SOCK_STREAM
        )
        env = runner_env_from_config(effective_runner_config)
        env["WORKER_IPC_FD"] = str(child_sock.fileno())
        try:
            self._runner_process = subprocess.Popen(
                [
                    sys.executable,
                    "-I",
                    "-u",
                    "-m",
                    "skill_worker.runner",
                ],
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

    async def shutdown(self) -> None:
        self.shutting_down = True
        await self.runner.close()
        await self._stop_local_runner()


def create_app(
    config: WorkerConfig,
    *,
    health_check: Callable[[], bool] | None = None,
    runner_config: RunnerConfig | None = None,
) -> FastAPI:
    if not isinstance(config, WorkerConfig):
        raise ConfigError("invalid worker configuration")

    readiness = health_check or (lambda: True)
    runtime = WorkerRuntime()
    semaphore = asyncio.Semaphore(config.max_concurrency)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await runtime.start(config, runner_config)
        try:
            yield
        finally:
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
        ready = (
            not runtime.fenced
            and not runtime.shutting_down
            and runtime.runner.ready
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

        try:
            raw_body = await _read_limited_body(request)
            exec_request = validate_exec_payload(raw_body, config)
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

        return CommandStreamingResponse(
            stream_command_response(exec_request, config, runtime.runner),
            lease,
            media_type="application/x-ndjson",
        )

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

    import uvicorn

    app = create_app(config, runner_config=runner_config)
    uvicorn.run(
        app,
        host=config.host,
        port=config.port,
        access_log=False,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
