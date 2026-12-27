from __future__ import annotations

from skill_worker.config import WorkerConfig

SYSTEM_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def build_clean_environment(config: WorkerConfig) -> dict[str, str]:
    home = str(config.home_dir)
    workspace = str(config.workspace_root)
    env = {
        "HOME": home,
        "USER": "worker",
        "TMPDIR": "/tmp",
        "LANG": "C.UTF-8",
        "TZ": config.tz,
        "PIP_USER": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "UV_CACHE_DIR": f"{home}/.cache/uv",
        "UV_TOOL_DIR": f"{home}/.local/share/uv/tools",
        "UV_TOOL_BIN_DIR": f"{home}/.local/bin",
        "NPM_CONFIG_PREFIX": f"{home}/.local",
        "NPM_CONFIG_CACHE": f"{home}/.npm",
        "XDG_CACHE_HOME": f"{home}/.cache",
        "XDG_CONFIG_HOME": f"{home}/.config",
        "PATH": f"{home}/.local/bin:{workspace}/bin:{SYSTEM_PATH}",
    }
    return env
