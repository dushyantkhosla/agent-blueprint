from __future__ import annotations

import asyncio
import ctypes
import os
import signal
import time
from dataclasses import dataclass

PR_SET_PDEATHSIG = 1
PR_SET_CHILD_SUBREAPER = 36

ZOMBIE_STATES = frozenset({"Z", "X"})


def set_child_subreaper() -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    result = libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)
    if result != 0:
        errno = ctypes.get_errno()
        raise OSError(errno, "prctl(PR_SET_CHILD_SUBREAPER) failed")


def set_parent_death_signal(signum: int = signal.SIGTERM) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    result = libc.prctl(PR_SET_PDEATHSIG, int(signum), 0, 0, 0)
    if result != 0:
        errno = ctypes.get_errno()
        raise OSError(errno, "prctl(PR_SET_PDEATHSIG) failed")


@dataclass(frozen=True)
class ProcessRecord:
    ppid: int
    state: str


def read_process_table(proc_root: str = "/proc") -> dict[int, ProcessRecord]:
    table: dict[int, ProcessRecord] = {}
    try:
        names = os.listdir(proc_root)
    except OSError:
        return table
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(f"{proc_root}/{name}/stat", "rb") as handle:
                data = handle.read()
        except OSError:
            continue
        close_index = data.rfind(b")")
        if close_index < 0:
            continue
        fields = data[close_index + 2 :].split()
        if len(fields) < 2:
            continue
        try:
            state = fields[0].decode("ascii", errors="replace")
            ppid = int(fields[1])
            pid = int(name)
        except ValueError:
            continue
        table[pid] = ProcessRecord(ppid=ppid, state=state)
    return table


def descendants_excluding_branches(
    root_pid: int,
    protected_roots: frozenset[int] | set[int],
    table: dict[int, ProcessRecord],
) -> set[int]:
    children: dict[int, list[int]] = {}
    for pid, record in table.items():
        children.setdefault(record.ppid, []).append(pid)

    descendants: set[int] = set()
    stack = [
        child
        for child in children.get(root_pid, [])
        if child not in protected_roots
    ]
    while stack:
        pid = stack.pop()
        if pid == root_pid or pid in protected_roots or pid in descendants:
            continue
        descendants.add(pid)
        stack.extend(children.get(pid, []))
    return descendants


def live_pids(
    pids: set[int], table: dict[int, ProcessRecord]
) -> set[int]:
    return {
        pid
        for pid in pids
        if pid in table and table[pid].state not in ZOMBIE_STATES
    }


def reap_direct_zombies(
    root_pid: int,
    table: dict[int, ProcessRecord],
    exclude: set[int] | frozenset[int] = frozenset(),
) -> None:
    for pid, record in list(table.items()):
        if record.ppid != root_pid or record.state != "Z" or pid in exclude:
            continue
        try:
            os.waitpid(pid, os.WNOHANG)
        except (ChildProcessError, OSError):
            pass


def signal_pids(pids: set[int], signum: int) -> None:
    for pid in pids:
        try:
            os.kill(pid, signum)
        except (ProcessLookupError, PermissionError, OSError):
            pass


async def terminate_descendants(
    root_pid: int,
    *,
    grace_seconds: float,
    verify_timeout_seconds: float,
    protected_roots: frozenset[int] | set[int] = frozenset(),
    exclude_reap: frozenset[int] | set[int] = frozenset(),
    proc_root: str = "/proc",
) -> bool:
    """Terminate every descendant of root_pid except protected branches.

    Sends SIGTERM, waits up to grace_seconds, then repeatedly SIGKILLs live
    descendants and reaps zombie direct children until /proc shows none left
    or verify_timeout_seconds expires.
    """
    protected = frozenset(protected_roots)
    reap_exclude = frozenset(exclude_reap) | protected

    def targets() -> set[int]:
        table = read_process_table(proc_root)
        reap_direct_zombies(root_pid, table, exclude=reap_exclude)
        descendants = descendants_excluding_branches(root_pid, protected, table)
        return live_pids(descendants, table)

    deadline = time.monotonic() + max(0.0, grace_seconds)
    while True:
        live = targets()
        if not live:
            return True
        signal_pids(live, signal.SIGTERM)
        now = time.monotonic()
        if now >= deadline:
            break
        await asyncio.sleep(min(0.02, max(0.0, deadline - now)))

    deadline = time.monotonic() + max(0.0, verify_timeout_seconds)
    while True:
        live = targets()
        if not live:
            return True
        signal_pids(live, signal.SIGKILL)
        now = time.monotonic()
        if now >= deadline:
            return False
        await asyncio.sleep(min(0.02, max(0.0, deadline - now)))
