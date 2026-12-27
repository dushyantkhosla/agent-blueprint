from __future__ import annotations

import asyncio
import hmac
import sys
from contextlib import asynccontextmanager, suppress
from typing import AsyncIterator, Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from skill_worker.config import ConfigError, WorkerConfig, config_from_env
from skill_worker.protocol import (
    MAX_BODY_BYTES,
    RequestError,
    validate_exec_payload,
)
from skill_worker.runtime import CommandStartError, WorkerRuntime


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
    """Streaming NDJSON response; command/slot cleanup is owned by the runtime."""

    def __init__(self, content, on_close: Callable[[], None] | None = None, **kwargs):
        super().__init__(content, **kwargs)
        self._on_close = on_close

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            close = getattr(self.body_iterator, "aclose", None)
            if close is not None:
                with suppress(Exception):
                    await close()
            if self._on_close is not None:
                with suppress(Exception):
                    self._on_close()


def create_app(
    config: WorkerConfig,
    *,
    health_check: Callable[[], bool] | None = None,
    on_fatal: Callable[[int], None] | None = None,
) -> FastAPI:
    if not isinstance(config, WorkerConfig):
        raise ConfigError("invalid worker configuration")

    readiness = health_check or (lambda: True)
    runtime = WorkerRuntime(config, on_fatal=on_fatal)
    semaphore = asyncio.Semaphore(config.max_concurrency)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await runtime.start()
        try:
            yield
        finally:
            await runtime.stop()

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
            runtime.runner_available
            and not runtime.fenced
            and not runtime.shutting_down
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

        try:
            session = await runtime.start_command(exec_request, lease)
        except CommandStartError as exc:
            lease.release()
            return error_response(503, exc.code, exc.message)
        except Exception:
            lease.release()
            raise

        return CommandStreamingResponse(
            runtime.stream_command(session),
            on_close=lambda: runtime.cancel_command(session, "cancelled"),
            media_type="application/x-ndjson",
        )

    return app


def main() -> None:
    try:
        config = config_from_env()
    except ConfigError as exc:
        print(f"skill-worker: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc

    import uvicorn

    holder: dict[str, uvicorn.Server] = {}

    def on_fatal(_code: int) -> None:
        server = holder.get("server")
        if server is not None:
            server.should_exit = True

    app = create_app(config, on_fatal=on_fatal)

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
            log_level="info",
        )
    )
    holder["server"] = server
    server.run()
    runtime = app.state.runtime
    if runtime.fatal_exit_code is not None:
        raise SystemExit(runtime.fatal_exit_code)


if __name__ == "__main__":
    main()
