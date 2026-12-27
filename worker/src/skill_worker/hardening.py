from __future__ import annotations

import ctypes
import resource

PR_SET_DUMPABLE = 4
PR_SET_NO_NEW_PRIVS = 38

_libc = ctypes.CDLL(None, use_errno=True)
_libc.prctl.argtypes = [
    ctypes.c_int,
    ctypes.c_ulong,
    ctypes.c_ulong,
    ctypes.c_ulong,
    ctypes.c_ulong,
]
_libc.prctl.restype = ctypes.c_int


def _prctl(option: int, argument: int) -> None:
    if _libc.prctl(option, argument, 0, 0, 0) != 0:
        errno = ctypes.get_errno()
        raise OSError(errno, "prctl failed")


def disable_core_dumps_and_tracing() -> None:
    """Prevent same-UID dumps, ptrace, and /proc env/mem/fd inspection."""
    _prctl(PR_SET_DUMPABLE, 0)
    try:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except (ValueError, OSError):
        pass


def enable_no_new_privs() -> None:
    _prctl(PR_SET_NO_NEW_PRIVS, 1)
