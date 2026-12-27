from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_SCRIPT = REPO_ROOT / "scripts" / "check-worker-dev-env.sh"
DEV_SCRIPT = REPO_ROOT / "scripts" / "dev.sh"
TOKEN_ENV_KEYS = ("PWA_AUTH_TOKEN", "WORKER_AUTH_TOKEN", "WORKER_DEV_AUTH_TOKEN")

PWA_SECRET = "dev-env-pwa-secret-value"
PROD_WORKER_SECRET = "dev-env-prod-worker-secret-value"
DEV_WORKER_SECRET = "dev-env-dev-worker-secret-value"


def _run_script(
    script: Path,
    env_file: Path,
    env_overrides: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = {key: value for key, value in os.environ.items() if key not in TOKEN_ENV_KEYS}
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        ["bash", str(script), str(env_file)],
        capture_output=True,
        text=True,
        timeout=10,
        env=env,
    )


def test_valid_dev_env_accepts_distinct_non_empty_dev_token(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"PWA_AUTH_TOKEN={PWA_SECRET}\n"
        f"WORKER_AUTH_TOKEN={PROD_WORKER_SECRET}\n"
        f"WORKER_DEV_AUTH_TOKEN={DEV_WORKER_SECRET}\n"
    )
    result = _run_script(ENV_SCRIPT, env_file)
    assert result.returncode == 0, result.stderr
    combined = result.stdout + result.stderr
    for secret in (PWA_SECRET, PROD_WORKER_SECRET, DEV_WORKER_SECRET):
        assert secret not in combined


@pytest.mark.parametrize(
    "env_text,expected_word",
    [
        (
            f"PWA_AUTH_TOKEN={PWA_SECRET}\n"
            f"WORKER_AUTH_TOKEN={PROD_WORKER_SECRET}\n",
            "WORKER_DEV_AUTH_TOKEN",
        ),
        (
            f"PWA_AUTH_TOKEN={PWA_SECRET}\n"
            f"WORKER_AUTH_TOKEN={PROD_WORKER_SECRET}\n"
            "WORKER_DEV_AUTH_TOKEN=\n",
            "WORKER_DEV_AUTH_TOKEN",
        ),
        (
            f"PWA_AUTH_TOKEN={PWA_SECRET}\n"
            f"WORKER_AUTH_TOKEN={PROD_WORKER_SECRET}\n"
            "WORKER_DEV_AUTH_TOKEN=   \n",
            "WORKER_DEV_AUTH_TOKEN",
        ),
        (
            f"PWA_AUTH_TOKEN={PWA_SECRET}\n"
            f"WORKER_AUTH_TOKEN={PROD_WORKER_SECRET}\n"
            f"WORKER_DEV_AUTH_TOKEN={PROD_WORKER_SECRET}\n",
            "distinct",
        ),
        (
            f"PWA_AUTH_TOKEN={PWA_SECRET}\n"
            f"WORKER_AUTH_TOKEN={PROD_WORKER_SECRET}\n"
            f"WORKER_DEV_AUTH_TOKEN={PWA_SECRET}\n",
            "distinct",
        ),
    ],
)
def test_missing_empty_or_shared_dev_token_fails_closed_without_secret_values(
    tmp_path, env_text, expected_word
):
    env_file = tmp_path / ".env"
    env_file.write_text(env_text)
    result = _run_script(ENV_SCRIPT, env_file)
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert expected_word in combined
    for secret in (PWA_SECRET, PROD_WORKER_SECRET, DEV_WORKER_SECRET):
        assert secret not in combined


def test_dev_token_alone_is_valid_without_requiring_production_token(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"PWA_AUTH_TOKEN={PWA_SECRET}\n"
        f"WORKER_DEV_AUTH_TOKEN={DEV_WORKER_SECRET}\n"
    )
    result = _run_script(ENV_SCRIPT, env_file)
    assert result.returncode == 0, result.stderr
    combined = result.stdout + result.stderr
    for secret in (PWA_SECRET, DEV_WORKER_SECRET):
        assert secret not in combined


@pytest.mark.parametrize(
    "env_text",
    [
        (
            f'PWA_AUTH_TOKEN="{DEV_WORKER_SECRET}"\n'
            f"WORKER_DEV_AUTH_TOKEN={DEV_WORKER_SECRET}\n"
        ),
        (
            f"PWA_AUTH_TOKEN='{DEV_WORKER_SECRET}'\n"
            f'WORKER_DEV_AUTH_TOKEN="{DEV_WORKER_SECRET}"\n'
        ),
        (
            f'PWA_AUTH_TOKEN="{PWA_SECRET}"\n'
            f"WORKER_AUTH_TOKEN='{PROD_WORKER_SECRET}'\n"
            f"WORKER_DEV_AUTH_TOKEN={PROD_WORKER_SECRET}\n"
        ),
        (
            f"PWA_AUTH_TOKEN={PWA_SECRET}\n"
            f'WORKER_AUTH_TOKEN="{PROD_WORKER_SECRET}"\n'
            f"WORKER_DEV_AUTH_TOKEN='{PWA_SECRET}'\n"
        ),
    ],
)
def test_quoted_dotenv_dev_token_is_compared_by_effective_value(tmp_path, env_text):
    env_file = tmp_path / ".env"
    env_file.write_text(env_text)
    result = _run_script(ENV_SCRIPT, env_file)
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert "distinct" in combined
    for secret in (PWA_SECRET, PROD_WORKER_SECRET, DEV_WORKER_SECRET):
        assert secret not in combined


@pytest.mark.parametrize(
    "env_overrides",
    [
        {"WORKER_DEV_AUTH_TOKEN": PWA_SECRET},
        {"PWA_AUTH_TOKEN": DEV_WORKER_SECRET},
        {"WORKER_DEV_AUTH_TOKEN": PROD_WORKER_SECRET},
        {"WORKER_AUTH_TOKEN": DEV_WORKER_SECRET},
    ],
)
def test_shell_environment_takes_precedence_over_dotenv_dev_tokens(
    tmp_path, env_overrides
):
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"PWA_AUTH_TOKEN={PWA_SECRET}\n"
        f"WORKER_AUTH_TOKEN={PROD_WORKER_SECRET}\n"
        f"WORKER_DEV_AUTH_TOKEN={DEV_WORKER_SECRET}\n"
    )
    result = _run_script(ENV_SCRIPT, env_file, env_overrides)
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert "distinct" in combined
    for secret in (PWA_SECRET, PROD_WORKER_SECRET, DEV_WORKER_SECRET):
        assert secret not in combined


def _dev_project(tmp_path: Path, env_text: str) -> tuple[Path, Path]:
    project = tmp_path / "project"
    scripts = project / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "dev.sh").write_text(DEV_SCRIPT.read_text())
    (scripts / "dev.sh").chmod(0o755)
    (scripts / "check-worker-dev-env.sh").write_text(ENV_SCRIPT.read_text())
    (scripts / "check-worker-dev-env.sh").chmod(0o755)
    lib = REPO_ROOT / "scripts" / "worker-env-lib.sh"
    (scripts / "worker-env-lib.sh").write_text(lib.read_text())
    (project / ".env").write_text(env_text)
    for relative in (
        "voice-gateway/Dockerfile",
        "voice-gateway/pyproject.toml",
        "voice-gateway/uv.lock",
        "worker/Dockerfile",
        "worker/pyproject.toml",
        "worker/uv.lock",
        "worker/firewall/Dockerfile",
        "worker/firewall/entrypoint.py",
        "worker/firewall/resolv.conf",
        "worker/src/skill_worker/__init__.py",
    ):
        path = project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"fixture {relative}\n")
    (project / "app").mkdir()
    return project, scripts


def _fake_commands(tmp_path: Path, project: Path) -> tuple[Path, Path, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker_log = tmp_path / "docker.log"
    compose_env_out = tmp_path / "compose-env.txt"
    env_out = tmp_path / "npm-env.txt"
    docker = bin_dir / "docker"
    docker.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> "{docker_log}"\n'
        f'if [ "$1" = "compose" ]; then env > "{compose_env_out}"; fi\n'
        'if [ "$1" = "image" ] && [ "$2" = "inspect" ]; then exit 0; fi\n'
        "exit 0\n"
    )
    docker.chmod(0o755)
    lsof = bin_dir / "lsof"
    lsof.write_text("#!/usr/bin/env bash\nexit 1\n")
    lsof.chmod(0o755)
    npm = bin_dir / "npm"
    npm.write_text(
        "#!/usr/bin/env bash\n"
        f'env > "{env_out}"\n'
        "exit 0\n"
    )
    npm.chmod(0o755)
    return bin_dir, docker_log, env_out


def _parse_env_file(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    for line in path.read_text().splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            env[key] = value
    return env


def test_dev_script_fails_before_docker_when_dev_token_is_missing(tmp_path):
    project, _ = _dev_project(
        tmp_path,
        f"PWA_AUTH_TOKEN={PWA_SECRET}\n"
        f"WORKER_AUTH_TOKEN={PROD_WORKER_SECRET}\n",
    )
    bin_dir, docker_log, env_out = _fake_commands(tmp_path, project)
    result = subprocess.run(
        ["bash", str(project / "scripts" / "dev.sh")],
        env={
            **{key: value for key, value in os.environ.items() if key not in TOKEN_ENV_KEYS},
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
        },
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert "WORKER_DEV_AUTH_TOKEN" in combined
    for secret in (PWA_SECRET, PROD_WORKER_SECRET):
        assert secret not in combined
    assert not docker_log.exists()
    assert not env_out.exists()


def test_dev_script_starts_dev_worker_and_hands_host_agent_dev_url_and_token(tmp_path):
    project, _ = _dev_project(
        tmp_path,
        f"PWA_AUTH_TOKEN={PWA_SECRET}\n"
        f"WORKER_AUTH_TOKEN={PROD_WORKER_SECRET}\n"
        f"WORKER_DEV_AUTH_TOKEN={DEV_WORKER_SECRET}\n"
        'WORKER_DEV_CREDENTIALS={"DEV_ONLY_STORAGE":"not-a-real-secret"}\n'
        f'WORKER_CREDENTIALS={{"PROD_ONLY_KEY":"prod-worker-credential"}}\n'
        "WORKER_DEV_PORT=18999\n",
    )
    bin_dir, docker_log, env_out = _fake_commands(tmp_path, project)
    result = subprocess.run(
        ["bash", str(project / "scripts" / "dev.sh")],
        env={
            **{key: value for key, value in os.environ.items() if key not in TOKEN_ENV_KEYS},
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
        },
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    captured = env_out.read_text()
    assert "WORKER_URL=http://127.0.0.1:18999\n" in captured
    assert f"WORKER_AUTH_TOKEN={DEV_WORKER_SECRET}\n" in captured
    assert PROD_WORKER_SECRET not in captured
    assert "prod-worker-credential" not in captured
    assert "not-a-real-secret" not in captured

    compose_calls = [
        line
        for line in docker_log.read_text().splitlines()
        if "compose" in line
    ]
    up_calls = [line for line in compose_calls if " up " in f" {line} "]
    assert up_calls, compose_calls
    up = up_calls[-1]
    for service in ("voice-gateway", "worker-firewall-dev", "worker-dev"):
        assert service in up.split()
    assert " worker " not in f" {up} "
    assert "worker-firewall " not in f" {up} "
    removed = [
        line for line in docker_log.read_text().splitlines() if line.startswith("rm ")
    ]
    assert removed
    assert all("voice-gateway-dev" in line or "worker-dev" in line or "worker-firewall-dev" in line for line in removed)
    assert not any(
        name in line
        for line in removed
        for name in (" worker ", " worker-firewall ")
    )


def test_dev_script_compose_interpolation_succeeds_without_production_worker_token(
    tmp_path,
):
    project, _ = _dev_project(
        tmp_path,
        f"PWA_AUTH_TOKEN={PWA_SECRET}\n"
        f"WORKER_DEV_AUTH_TOKEN={DEV_WORKER_SECRET}\n",
    )
    bin_dir, docker_log, env_out = _fake_commands(tmp_path, project)
    result = subprocess.run(
        ["bash", str(project / "scripts" / "dev.sh")],
        env={
            **{key: value for key, value in os.environ.items() if key not in TOKEN_ENV_KEYS},
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
        },
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    compose_env = _parse_env_file(tmp_path / "compose-env.txt")
    compose_token = compose_env.get("WORKER_AUTH_TOKEN", "")
    assert compose_token, "dev compose invocation must satisfy unselected prod interpolation"
    assert compose_token != DEV_WORKER_SECRET
    host_env = _parse_env_file(env_out)
    assert host_env.get("WORKER_URL", "").startswith("http://127.0.0.1:")
    assert host_env.get("WORKER_AUTH_TOKEN") == DEV_WORKER_SECRET
    assert compose_token not in env_out.read_text()
    assert PROD_WORKER_SECRET not in compose_env.values()


def test_dev_script_uses_compose_quoting_interpolation_and_shell_precedence(
    tmp_path,
):
    marker = tmp_path / "must-not-execute"
    env_text = (
        f"PWA_AUTH_TOKEN={PWA_SECRET}\n"
        "WORKER_AUTH_TOKEN="
        '"prod-${PWA_AUTH_TOKEN}"\n'
        f"WORKER_DEV_AUTH_TOKEN=dev-$(touch {marker})\n"
        "WORKER_DEV_CREDENTIALS='{\"ONLY\":\"$literal-${PWA_AUTH_TOKEN}\"}'\n"
        "WORKER_DEV_PORT=18998\n"
    )
    project, _ = _dev_project(tmp_path, env_text)
    bin_dir, docker_log, env_out = _fake_commands(tmp_path, project)
    result = subprocess.run(
        ["bash", str(project / "scripts" / "dev.sh")],
        env={
            **{key: value for key, value in os.environ.items() if key not in TOKEN_ENV_KEYS},
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
        },
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert not marker.exists(), "dev.sh evaluated .env as shell code"
    host_env = _parse_env_file(env_out)
    assert host_env.get("WORKER_URL") == "http://127.0.0.1:18998"
    assert host_env.get("WORKER_AUTH_TOKEN") == f"dev-$(touch {marker})"
    assert "WORKER_DEV_CREDENTIALS" not in host_env
    compose_env = _parse_env_file(tmp_path / "compose-env.txt")
    assert compose_env.get("WORKER_DEV_AUTH_TOKEN") == f"dev-$(touch {marker})"
    assert compose_env.get("WORKER_AUTH_TOKEN") == f"prod-{PWA_SECRET}"
    assert (
        compose_env.get("WORKER_DEV_CREDENTIALS")
        == '{"ONLY":"$literal-${PWA_AUTH_TOKEN}"}'
    )
    for secret in (PWA_SECRET, f"prod-{PWA_SECRET}"):
        assert secret not in result.stdout + result.stderr


def test_dev_script_shell_environment_takes_precedence_over_dotenv(tmp_path):
    env_text = (
        f"PWA_AUTH_TOKEN={PWA_SECRET}\n"
        "WORKER_AUTH_TOKEN=prod-token\n"
        "WORKER_DEV_AUTH_TOKEN=file-dev-token\n"
    )
    project, _ = _dev_project(tmp_path, env_text)
    bin_dir, docker_log, env_out = _fake_commands(tmp_path, project)
    result = subprocess.run(
        ["bash", str(project / "scripts" / "dev.sh")],
        env={
            **{key: value for key, value in os.environ.items() if key not in TOKEN_ENV_KEYS},
            "WORKER_DEV_AUTH_TOKEN": PWA_SECRET,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
        },
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert "distinct" in combined
    assert PWA_SECRET not in combined
    assert not docker_log.exists()


def test_dev_script_honors_dotenv_interpolation_and_multiline_credentials(tmp_path):
    env_text = (
        f"PWA_AUTH_TOKEN={PWA_SECRET}\n"
        "WORKER_AUTH_TOKEN=prod-token\n"
        f"WORKER_DEV_AUTH_TOKEN=\"dev-${{PWA_AUTH_TOKEN}}-suffix\"\n"
        "WORKER_DEV_CREDENTIALS=\"multi\nline-$PWA_AUTH_TOKEN\"\n"
        "WORKER_DEV_PORT=18997\n"
    )
    project, _ = _dev_project(tmp_path, env_text)
    bin_dir, docker_log, env_out = _fake_commands(tmp_path, project)
    result = subprocess.run(
        ["bash", str(project / "scripts" / "dev.sh")],
        env={
            **{key: value for key, value in os.environ.items() if key not in TOKEN_ENV_KEYS},
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
        },
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    expected_dev = f"dev-{PWA_SECRET}-suffix"
    host_env = _parse_env_file(env_out)
    assert host_env.get("WORKER_AUTH_TOKEN") == expected_dev
    assert "WORKER_DEV_CREDENTIALS" not in host_env
    compose_text = (tmp_path / "compose-env.txt").read_text()
    compose_env = _parse_env_file(tmp_path / "compose-env.txt")
    assert compose_env.get("WORKER_AUTH_TOKEN") == "prod-token"
    assert compose_env.get("WORKER_DEV_AUTH_TOKEN") == expected_dev
    assert f"WORKER_DEV_CREDENTIALS=multi\nline-{PWA_SECRET}\n" in compose_text
    assert PWA_SECRET not in result.stdout + result.stderr


def test_dev_script_tolerates_compose_valid_non_shell_key_names(tmp_path):
    env_text = (
        f"PWA_AUTH_TOKEN={PWA_SECRET}\n"
        "WORKER_AUTH_TOKEN=prod-token\n"
        "WORKER_DEV_AUTH_TOKEN=dev-token\n"
        "DASH-KEY=hyphen\n"
        "DOT.KEY=dot\n"
        "1DIGIT=digit\n"
    )
    project, _ = _dev_project(tmp_path, env_text)
    bin_dir, docker_log, env_out = _fake_commands(tmp_path, project)
    result = subprocess.run(
        ["bash", str(project / "scripts" / "dev.sh")],
        env={
            **{key: value for key, value in os.environ.items() if key not in TOKEN_ENV_KEYS},
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
        },
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert PWA_SECRET not in result.stdout + result.stderr
    assert docker_log.exists()
