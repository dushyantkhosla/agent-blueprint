from __future__ import annotations

import os
import secrets
from pathlib import Path


def _probe_directory(path: Path) -> bool:
    if not path.is_dir():
        return False
    probe = path / f".skill-worker-write-{os.getpid()}-{secrets.token_hex(8)}"
    created = False
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(probe, flags, 0o600)
        created = True
        try:
            os.write(fd, b"ok")
        finally:
            os.close(fd)
        return True
    except OSError:
        return False
    finally:
        if created:
            try:
                os.unlink(probe)
            except OSError:
                pass


def check_writable_workspace(
    workspace_root: Path, home_dir: Path
) -> list[str]:
    """Return labels of required worker-writable paths that fail a write probe."""
    workspace = Path(workspace_root)
    home = Path(home_dir)
    checks = (
        ("scratch", workspace),
        ("home", home),
        ("artifacts", workspace / "artifacts"),
    )
    return [label for label, path in checks if not _probe_directory(path)]
