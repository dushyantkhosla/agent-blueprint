from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from skill_worker.config import WorkerConfig

MAX_BODY_BYTES = 64 * 1024
MAX_COMMAND_BYTES = 32 * 1024
MAX_CWD_BYTES = 4096
MAX_LINE_BYTES = 64 * 1024
MAX_OUTPUT_CHUNK_BYTES = 16 * 1024
ALLOWED_FIELDS = frozenset({"command", "cwd", "timeout"})


class RequestError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ExecRequest:
    command: str
    cwd: Path
    timeout_seconds: float


def encode_event(event: dict[str, Any]) -> bytes:
    return (
        json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        + b"\n"
    )


def take_utf8_prefix(text: str, max_bytes: int) -> str:
    if max_bytes <= 0 or not text:
        return ""
    total = 0
    count = 0
    for char in text:
        size = len(char.encode("utf-8"))
        if total + size > max_bytes:
            break
        total += size
        count += 1
    return text[:count]


def split_output_chunks(
    text: str, max_bytes: int = MAX_OUTPUT_CHUNK_BYTES
) -> list[str]:
    pieces: list[str] = []
    remaining = text
    while remaining:
        chunk = take_utf8_prefix(remaining, max_bytes)
        if not chunk:
            # A single spec-compliant Unicode scalar is at most 4 bytes.
            chunk = remaining[:1]
        pieces.append(chunk)
        remaining = remaining[len(chunk) :]
    return pieces


def _split_output_text(text: str) -> list[str]:
    pieces: list[str] = []
    remaining = text
    while remaining:
        initial = split_output_chunks(remaining, MAX_OUTPUT_CHUNK_BYTES)[0]
        candidate = initial
        if len(encode_event({"type": "output", "data": candidate})) > MAX_LINE_BYTES:
            low, high = 1, len(candidate)
            best = 1
            while low <= high:
                middle = (low + high) // 2
                if (
                    len(encode_event({"type": "output", "data": candidate[:middle]}))
                    <= MAX_LINE_BYTES
                ):
                    best = middle
                    low = middle + 1
                else:
                    high = middle - 1
            candidate = candidate[:best]
        pieces.append(candidate)
        remaining = remaining[len(candidate) :]
    return pieces


def output_event_lines(text: str) -> list[bytes]:
    if not text:
        return []
    return [
        encode_event({"type": "output", "data": piece})
        for piece in _split_output_text(text)
    ]


def _utf8_length(value: str) -> int:
    try:
        return len(value.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise RequestError(
            400, "invalid_request", "request contains invalid text"
        ) from exc


def _reject_json_constant(_value: str) -> Any:
    raise ValueError("non-finite JSON constant")


def _invalid_timeout() -> RequestError:
    return RequestError(
        400,
        "invalid_timeout",
        "timeout must be a positive number no greater than the maximum",
    )


def _resolve_cwd(workspace_root: Path, raw_cwd: str) -> Path:
    if "\x00" in raw_cwd:
        raise RequestError(400, "invalid_cwd", "cwd must not contain NUL")
    try:
        cwd_bytes = len(raw_cwd.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise RequestError(400, "invalid_cwd", "cwd contains invalid text") from exc
    if cwd_bytes > MAX_CWD_BYTES:
        raise RequestError(400, "invalid_cwd", "cwd is too long")

    root_real = os.path.realpath(os.fspath(workspace_root))
    candidate = raw_cwd if os.path.isabs(raw_cwd) else os.path.join(root_real, raw_cwd)
    resolved = os.path.realpath(candidate)
    try:
        inside = os.path.commonpath([root_real, resolved]) == root_real
    except ValueError:
        inside = False
    if not inside:
        raise RequestError(400, "invalid_cwd", "cwd must stay inside the workspace")
    if not os.path.isdir(resolved):
        raise RequestError(400, "invalid_cwd", "cwd must be an existing directory")
    return Path(resolved)


def validate_exec_payload(raw_body: bytes, config: WorkerConfig) -> ExecRequest:
    if len(raw_body) > MAX_BODY_BYTES:
        raise RequestError(413, "request_too_large", "request body exceeds 64 KiB")
    try:
        text = raw_body.decode("utf-8")
        payload = json.loads(text, parse_constant=_reject_json_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise RequestError(
            400, "invalid_request", "request body must be a JSON object"
        ) from exc

    if not isinstance(payload, dict):
        raise RequestError(400, "invalid_request", "request body must be a JSON object")
    unknown = set(payload) - ALLOWED_FIELDS
    if unknown:
        raise RequestError(400, "invalid_request", "request contains unknown fields")
    if "command" not in payload:
        raise RequestError(400, "invalid_request", "command is required")

    command = payload["command"]
    if not isinstance(command, str) or command == "":
        raise RequestError(400, "invalid_request", "command must be a non-empty string")
    if "\x00" in command:
        raise RequestError(400, "invalid_request", "command must not contain NUL")
    if _utf8_length(command) > MAX_COMMAND_BYTES:
        raise RequestError(400, "invalid_request", "command exceeds 32 KiB")

    if "cwd" in payload:
        raw_cwd = payload["cwd"]
        if not isinstance(raw_cwd, str):
            raise RequestError(400, "invalid_cwd", "cwd must be a string")
        resolved_cwd = _resolve_cwd(config.workspace_root, raw_cwd)
    else:
        resolved_cwd = _resolve_cwd(config.workspace_root, "")

    if "timeout" in payload:
        timeout = payload["timeout"]
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise _invalid_timeout()
        if isinstance(timeout, int):
            invalid_timeout = (
                timeout <= 0 or timeout > config.max_timeout_seconds
            )
        else:
            invalid_timeout = (
                not math.isfinite(timeout)
                or timeout <= 0
                or timeout > config.max_timeout_seconds
            )
        if invalid_timeout:
            raise _invalid_timeout()
        try:
            timeout_seconds = float(timeout)
        except OverflowError as exc:
            raise _invalid_timeout() from exc
    else:
        timeout_seconds = float(config.default_timeout_seconds)

    return ExecRequest(command=command, cwd=resolved_cwd, timeout_seconds=timeout_seconds)
