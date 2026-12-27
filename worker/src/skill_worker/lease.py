from __future__ import annotations

import json
import math
import os
import secrets
import stat
import time
from dataclasses import dataclass
from pathlib import Path

LEASE_VERSION = 1
MAX_LEASE_FILE_BYTES = 4096
FUTURE_SKEW_SECONDS = 1.0


@dataclass(frozen=True)
class LeaseStatus:
    fresh: bool
    reason: str
    sequence: int | None = None
    timestamp: float | None = None


def _lease_path(path: Path | str) -> Path:
    return path if isinstance(path, Path) else Path(path)


def write_lease(
    path: Path | str, sequence: int, *, now: float | None = None
) -> None:
    """Atomically write a verified firewall lease (timestamp/counter only)."""
    lease_path = _lease_path(path)
    if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
        raise ValueError("lease sequence must be a non-negative integer")
    timestamp = float(time.time() if now is None else now)
    if not math.isfinite(timestamp):
        raise ValueError("lease timestamp must be finite")
    payload = json.dumps(
        {
            "version": LEASE_VERSION,
            "timestamp": timestamp,
            "sequence": sequence,
        },
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii") + b"\n"
    if len(payload) > MAX_LEASE_FILE_BYTES:
        raise ValueError("lease payload exceeds limit")
    directory = lease_path.parent
    temp_name = f".{lease_path.name}.tmp.{os.getpid()}.{secrets.token_hex(4)}"
    temp_path = directory / temp_name
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(temp_path, flags, 0o644)
    try:
        try:
            os.fchmod(fd, 0o644)
            os.write(fd, payload)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temp_path, lease_path)
        try:
            dir_fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    except BaseException:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


def clear_lease(path: Path | str) -> None:
    """Best-effort removal of the lease file (missing file is fine)."""
    lease_path = _lease_path(path)
    try:
        lease_path.unlink()
    except FileNotFoundError:
        return
    except OSError:
        return


def check_lease(
    path: Path | str,
    max_age_seconds: float,
    *,
    now: float | None = None,
) -> LeaseStatus:
    """Return whether the lease file is a fresh, verified firewall lease."""
    lease_path = _lease_path(path)
    if (
        isinstance(max_age_seconds, bool)
        or not isinstance(max_age_seconds, (int, float))
        or not math.isfinite(max_age_seconds)
        or max_age_seconds <= 0
    ):
        return LeaseStatus(False, "invalid")
    try:
        flags = os.O_RDONLY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(lease_path, flags)
    except FileNotFoundError:
        return LeaseStatus(False, "missing")
    except OSError:
        return LeaseStatus(False, "unreadable")
    try:
        try:
            stat_result = os.fstat(fd)
            if not stat.S_ISREG(stat_result.st_mode):
                return LeaseStatus(False, "invalid")
            if stat_result.st_size > MAX_LEASE_FILE_BYTES:
                return LeaseStatus(False, "invalid")
            raw = os.read(fd, MAX_LEASE_FILE_BYTES + 1)
        except OSError:
            return LeaseStatus(False, "unreadable")
    finally:
        os.close(fd)
    if len(raw) > MAX_LEASE_FILE_BYTES:
        return LeaseStatus(False, "invalid")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return LeaseStatus(False, "invalid")
    if not isinstance(payload, dict):
        return LeaseStatus(False, "invalid")
    if payload.get("version") != LEASE_VERSION:
        return LeaseStatus(False, "invalid")
    timestamp = payload.get("timestamp")
    sequence = payload.get("sequence")
    if (
        isinstance(timestamp, bool)
        or not isinstance(timestamp, (int, float))
        or not math.isfinite(timestamp)
    ):
        return LeaseStatus(False, "invalid")
    if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
        return LeaseStatus(False, "invalid")
    current = time.time() if now is None else now
    age = current - float(timestamp)
    if age < -FUTURE_SKEW_SECONDS:
        return LeaseStatus(False, "future")
    if age > max_age_seconds:
        return LeaseStatus(False, "stale")
    return LeaseStatus(
        True,
        "fresh",
        sequence=sequence,
        timestamp=float(timestamp),
    )
