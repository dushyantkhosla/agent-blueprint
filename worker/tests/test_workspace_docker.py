from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import httpx
import pytest

from conftest import AUTH_HEADERS, TOKEN
from skill_worker.lease import write_lease

WORKER_DIR = Path(__file__).resolve().parents[1]
DOCKER_ENABLED = os.environ.get("WORKER_TEST_DOCKER") == "1"
CREDENTIAL_SECRET = "docker-workspace-credential-3322"
PWA_SECRET = "docker-workspace-pwa-4455"
AGENT_SECRET = "docker-workspace-agent-6677"


def _docker(*args: str, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _wait_health(
    port: int, name: str, *, expected: int = 200, timeout: float = 40.0
) -> httpx.Response:
    deadline = time.monotonic() + timeout
    last: httpx.Response | None = None
    while time.monotonic() < deadline:
        try:
            response = httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=1)
            last = response
            if response.status_code == expected:
                return response
        except httpx.HTTPError:
            pass
        logs = _docker("logs", name, timeout=5)
        if "Traceback" in logs.stderr or "bootstrap:" in logs.stderr:
            pytest.fail(f"container failed to start: {logs.stderr}")
        state = _docker("inspect", "-f", "{{.State.Running}}", name, timeout=5)
        if state.stdout.strip() == "false":
            pytest.fail(
                f"container exited before health={expected}: "
                f"{_docker('logs', name, timeout=5).stderr}"
            )
        time.sleep(0.1)
    raise AssertionError(
        f"worker did not return health {expected}; last={last!r}; "
        f"logs={_docker('logs', name, timeout=5).stderr}"
    )


def _run_command(
    port: int,
    command: str,
    *,
    expected_exit: int = 0,
    timeout: float = 30.0,
) -> str:
    events: list[dict] = []
    with httpx.Client(timeout=timeout) as client:
        with client.stream(
            "POST",
            f"http://127.0.0.1:{port}/exec",
            headers=AUTH_HEADERS,
            json={"command": command},
        ) as response:
            assert response.status_code == 200
            for line in response.iter_lines():
                if line:
                    events.append(json.loads(line))
    assert events[0] == {"type": "started"}
    terminal = [event for event in events if event.get("type") in {"exit", "error"}]
    assert terminal == [{"type": "exit", "exit_code": expected_exit}], terminal
    return "".join(
        event["data"] for event in events if event.get("type") == "output"
    )


def _start_worker(
    image: str,
    name: str,
    *,
    port: int | None = None,
    workspace_volume: str | None = None,
    home_volume: str | None = None,
    skills_dir: Path | None = None,
    bin_dir: Path | None = None,
    artifacts_dir: Path | None = None,
    artifacts_ro: bool = False,
    lease_dir: Path | None = None,
    extra_env: dict[str, str] | None = None,
) -> int:
    if port is None:
        port = _free_port()
    if lease_dir is None:
        lease_dir = (
            Path(tempfile.gettempdir()) / f"worker-lease-{uuid.uuid4().hex[:8]}"
        )
    lease_dir.mkdir(parents=True, exist_ok=True)
    lease_dir.chmod(0o755)
    lease_file = lease_dir / "lease.json"
    write_lease(lease_file, sequence=1)
    lease_file.chmod(0o644)
    workspace_volume = workspace_volume or f"worker-ws-{uuid.uuid4().hex[:8]}"
    home_volume = home_volume or f"worker-home-{uuid.uuid4().hex[:8]}"
    args = [
        "-d",
        "--name",
        name,
        "--cap-drop",
        "ALL",
        "--cap-add",
        "SETUID",
        "--cap-add",
        "SETGID",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,size=16m,mode=1777",
        "--memory",
        "256m",
        "--cpus",
        "0.5",
        "--pids-limit",
        "128",
        "-p",
        f"127.0.0.1:{port}:8787",
        "-v",
        f"{workspace_volume}:/workspace",
        "-v",
        f"{home_volume}:/home/worker",
        "-v",
        f"{lease_dir}:/run/worker-firewall:ro",
        "-e",
        "WORKER_FIREWALL_LEASE_PATH=/run/worker-firewall/lease.json",
        "-e",
        "WORKER_FIREWALL_LEASE_MAX_AGE_SECONDS=3600",
        "-e",
        f"WORKER_AUTH_TOKEN={TOKEN}",
        "-e",
        f"WORKER_CREDENTIALS={json.dumps({'DEMO_WORKER_KEY': CREDENTIAL_SECRET})}",
        "-e",
        f"PWA_AUTH_TOKEN={PWA_SECRET}",
        "-e",
        f"OPENAI_API_KEY={AGENT_SECRET}",
        "-e",
        f"OPENROUTER_API_KEY={AGENT_SECRET}",
        "-e",
        "WORKER_TZ=Europe/London",
    ]
    if skills_dir is not None:
        args += ["-v", f"{skills_dir}:/workspace/skills:ro"]
    if bin_dir is not None:
        args += ["-v", f"{bin_dir}:/workspace/bin:ro"]
    if artifacts_dir is not None:
        mode = ":ro" if artifacts_ro else ""
        args += ["-v", f"{artifacts_dir}:/workspace/artifacts{mode}"]
    for key, value in (extra_env or {}).items():
        args += ["-e", f"{key}={value}"]
    args.append(image)
    result = _docker("run", *args, timeout=60)
    assert result.returncode == 0, result.stderr
    return port


def _cleanup(
    name: str,
    *,
    volumes: tuple[str, ...] = (),
    image: str | None = None,
) -> None:
    _docker("rm", "-f", name, timeout=30)
    for volume in volumes:
        _docker("volume", "rm", "-f", volume, timeout=30)
    if image is not None:
        _docker("rmi", "-f", image, timeout=120)


@pytest.fixture(scope="module")
def docker_root(tmp_path_factory):
    if not DOCKER_ENABLED:
        pytest.skip(
            "set WORKER_TEST_DOCKER=1 to run real worker image/workspace tests"
        )
    if shutil.which("docker") is None:
        pytest.skip("docker CLI is unavailable")
    check = _docker("info", "--format", "{{.ServerVersion}}", timeout=15)
    if check.returncode != 0:
        pytest.skip("docker daemon is unavailable")
    base = Path(
        os.environ.get(
            "WORKER_TEST_DOCKER_DIR",
            str(tmp_path_factory.mktemp("worker-workspace-docker")),
        )
    )
    base.mkdir(parents=True, exist_ok=True)
    return base


@pytest.fixture(scope="module")
def worker_build_dir(docker_root: Path):
    build_dir = docker_root / f"build-{os.getpid()}"
    if build_dir.exists():
        shutil.rmtree(build_dir)
    build_dir.mkdir()
    for name in (
        "Dockerfile",
        ".dockerignore",
        "pyproject.toml",
        "uv.lock",
        "README.md",
    ):
        source = WORKER_DIR / name
        if source.exists():
            shutil.copy2(source, build_dir / name)
    shutil.copytree(WORKER_DIR / "src", build_dir / "src")
    return build_dir


@pytest.fixture(scope="module")
def worker_image(worker_build_dir: Path):
    image = f"skill-worker-workspace-test:{os.getpid()}"
    built = _docker("build", "-t", image, str(worker_build_dir), timeout=900)
    assert built.returncode == 0, built.stderr
    yield image
    _docker("rmi", "-f", image, timeout=120)


def test_worker_image_toolchain_workspace_exchange_env_and_hardening(
    worker_image: str, docker_root: Path
):
    work = docker_root / f"exchange-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    work.mkdir()
    skills_dir = work / "skills"
    (skills_dir / "demo").mkdir(parents=True)
    (skills_dir / "demo" / "SKILL.md").write_text("demo skill body\n")
    bin_dir = work / "bin"
    bin_dir.mkdir()
    tool = bin_dir / "worker-bin-tool"
    tool.write_text("#!/bin/sh\nprintf 'bin-tool:%s\\n' \"$1\"\n")
    tool.chmod(0o755)
    artifacts_dir = work / "artifacts"
    artifacts_dir.mkdir()
    artifacts_dir.chmod(0o777)
    (artifacts_dir / "staged-input.txt").write_text("host staged input\n")
    # Agent-only paths on the host: none of these are mounted into the worker.
    (work / "soul.md").write_text("agent soul")
    (work / "extensions").mkdir()
    (work / "data").mkdir()

    name = f"worker-workspace-test-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    workspace_volume = f"worker-ws-{uuid.uuid4().hex[:8]}"
    home_volume = f"worker-home-{uuid.uuid4().hex[:8]}"
    try:
        port = _start_worker(
            worker_image,
            name,
            workspace_volume=workspace_volume,
            home_volume=home_volume,
            skills_dir=skills_dir,
            bin_dir=bin_dir,
            artifacts_dir=artifacts_dir,
        )
        _wait_health(port, name)

        inspect = json.loads(_docker("inspect", name).stdout)[0]
        host_config = inspect["HostConfig"]
        assert host_config["ReadonlyRootfs"] is True
        assert host_config["Memory"] == 256 * 1024 * 1024
        assert host_config["NanoCpus"] == 500_000_000
        assert host_config["PidsLimit"] == 128
        assert "ALL" in host_config["CapDrop"]
        assert {
            cap.removeprefix("CAP_") for cap in host_config["CapAdd"]
        } == {"SETUID", "SETGID"}
        assert "size=16m" in host_config["Tmpfs"]["/tmp"]
        binds = host_config["Binds"]
        assert f"{skills_dir}:/workspace/skills:ro" in binds
        assert f"{bin_dir}:/workspace/bin:ro" in binds
        assert any(
            bind.startswith(f"{artifacts_dir}:/workspace/artifacts")
            and not bind.endswith(":ro")
            for bind in binds
        )
        assert all(
            not any(
                marker in bind
                for marker in ("/data:", "/extensions:", "/soul.md:")
            )
            for bind in binds
        )

        toolchain_output = _run_command(
            port,
            """
set -eu
for cmd in bash python3 pip uv node npm npx ffmpeg git curl jq tar gzip unzip make gcc; do
  command -v "$cmd" >/dev/null || { echo "missing:$cmd"; exit 1; }
done
python3 -c 'import pathlib,sys; major,minor=sys.version_info[:2]; p=pathlib.Path(sys.prefix)/"lib"/f"python{major}.{minor}"/"EXTERNALLY-MANAGED"; print("pep668=" + ("present" if p.exists() else "absent"))'
if command -v yt-dlp >/dev/null 2>&1; then echo HAS_YT_DLP; else echo NO_YT_DLP; fi
python3 -c 'import importlib.util; print("yt_dlp=" + ("present" if importlib.util.find_spec("yt_dlp") else "absent"))'
ffmpeg -version | head -1 >/dev/null
printf 'ok\\n'
""",
        )
        assert "missing:" not in toolchain_output
        assert "pep668=absent" in toolchain_output
        assert "NO_YT_DLP" in toolchain_output
        assert "yt_dlp=absent" in toolchain_output
        assert toolchain_output.endswith("ok\n")

        workspace_output = _run_command(
            port,
            """
set -eu
printf 'uid=%s\\n' "$(id -u)"
printf 'cap-eff=%s\\n' "$(awk '/^CapEff:/{print $2}' /proc/self/status)"
printf 'no-new-privs=%s\\n' "$(awk '/^NoNewPrivs:/{print $2}' /proc/self/status)"
printf 'home=%s user=%s tmpdir=%s pip_user=%s tz=%s\\n' "$HOME" "$USER" "$TMPDIR" "$PIP_USER" "$TZ"
printf 'uvcache=%s\\n' "$UV_CACHE_DIR"
printf 'prefix=%s\\n' "$NPM_CONFIG_PREFIX"
printf 'path=%s\\n' "$PATH"
[ "$DEMO_WORKER_KEY" = '""" + CREDENTIAL_SECRET + """' ] && echo CRED_PRESENT
printf 'pwa=%s\\n' "${PWA_AUTH_TOKEN:-absent}"
printf 'openai=%s\\n' "${OPENAI_API_KEY:-absent}"
printf 'worker_token=%s\\n' "${WORKER_AUTH_TOKEN:-absent}"
if touch /etc/skill-worker-should-fail 2>/dev/null; then echo ROOTFS_WRITABLE; else echo ROOTFS_READONLY; fi
touch /tmp/skill-worker-ok && echo TMP_WRITABLE
printf 'tmp_kb=%s\\n' "$(df -Pk /tmp | awk 'NR==2 {print $2}')"
cat /workspace/skills/demo/SKILL.md
if touch /workspace/skills/evil 2>/dev/null; then echo SKILL_WRITABLE; else echo SKILL_READONLY; fi
if touch /workspace/bin/evil 2>/dev/null; then echo BIN_WRITABLE; else echo BIN_READONLY; fi
worker-bin-tool hello
printf 'staged:%s' "$(cat /workspace/artifacts/staged-input.txt)"
printf 'deliverable-from-worker\\n' > /workspace/artifacts/deliverable.txt
printf 'scratch-data' > /workspace/scratch.txt
printf 'home-cache-data' > "$HOME/cache.txt"
for p in /data /workspace/extensions /workspace/soul.md; do
  if [ -e "$p" ]; then echo "LEAK:$p"; fi
done
""",
        )
        assert "uid=1000\n" in workspace_output
        assert "cap-eff=0000000000000000\n" in workspace_output
        assert "no-new-privs=1\n" in workspace_output
        assert (
            "home=/home/worker user=worker tmpdir=/tmp pip_user=1 "
            "tz=Europe/London\n"
        ) in workspace_output
        assert "uvcache=/home/worker/.cache/uv\n" in workspace_output
        assert "prefix=/home/worker/.local\n" in workspace_output
        assert (
            "path=/home/worker/.local/bin:/workspace/bin:"
            "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n"
        ) in workspace_output
        assert "CRED_PRESENT\n" in workspace_output
        assert CREDENTIAL_SECRET not in workspace_output
        assert PWA_SECRET not in workspace_output
        assert AGENT_SECRET not in workspace_output
        assert "pwa=absent\n" in workspace_output
        assert "openai=absent\n" in workspace_output
        assert "worker_token=absent\n" in workspace_output
        assert "ROOTFS_READONLY\n" in workspace_output
        assert "TMP_WRITABLE\n" in workspace_output
        assert "ROOTFS_WRITABLE" not in workspace_output
        tmp_kb = int(
            next(
                line.split("=", 1)[1]
                for line in workspace_output.splitlines()
                if line.startswith("tmp_kb=")
            )
        )
        assert 0 < tmp_kb <= 16 * 1024
        assert "demo skill body\n" in workspace_output
        assert "SKILL_READONLY\n" in workspace_output
        assert "BIN_READONLY\n" in workspace_output
        assert "SKILL_WRITABLE" not in workspace_output
        assert "BIN_WRITABLE" not in workspace_output
        assert "bin-tool:hello\n" in workspace_output
        assert "staged:host staged input" in workspace_output
        assert "LEAK:" not in workspace_output

        assert (
            artifacts_dir / "deliverable.txt"
        ).read_text() == "deliverable-from-worker\n"

        # Worker-generated candidate skill is staged through untrusted
        # artifacts, then a local agent-style copy promotes it to read-only
        # skills; subsequent worker commands can read it but not modify it.
        _run_command(
            port,
            "mkdir -p /workspace/artifacts/candidate-skill && "
            "printf 'candidate skill from worker\\n' "
            "> /workspace/artifacts/candidate-skill/SKILL.md",
        )
        candidate = artifacts_dir / "candidate-skill"
        assert (candidate / "SKILL.md").read_text() == (
            "candidate skill from worker\n"
        )
        shutil.copytree(candidate, skills_dir / "candidate-skill")
        promote_output = _run_command(
            port,
            "cat /workspace/skills/candidate-skill/SKILL.md; "
            "if touch /workspace/skills/candidate-skill/SKILL.md 2>/dev/null; "
            "then echo PROMOTED_WRITABLE; else echo PROMOTED_READONLY; fi",
        )
        assert "candidate skill from worker\n" in promote_output
        assert "PROMOTED_READONLY\n" in promote_output
        assert "PROMOTED_WRITABLE" not in promote_output

        assert httpx.get(f"http://127.0.0.1:{port}/skills", timeout=5).status_code == 404
    finally:
        _cleanup(name, volumes=(workspace_volume, home_volume))
        shutil.rmtree(work, ignore_errors=True)


def test_scratch_and_home_persist_across_worker_restart(
    worker_image: str, docker_root: Path
):
    work = docker_root / f"persist-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    work.mkdir()
    artifacts_dir = work / "artifacts"
    artifacts_dir.mkdir()
    artifacts_dir.chmod(0o777)
    workspace_volume = f"worker-ws-{uuid.uuid4().hex[:8]}"
    home_volume = f"worker-home-{uuid.uuid4().hex[:8]}"
    first_name = f"worker-persist-a-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    second_name = f"worker-persist-b-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    try:
        port = _start_worker(
            worker_image,
            first_name,
            workspace_volume=workspace_volume,
            home_volume=home_volume,
            artifacts_dir=artifacts_dir,
        )
        _wait_health(port, first_name)
        _run_command(
            port,
            "printf 'scratch-v1' > /workspace/scratch-persist.txt; "
            "printf 'home-v1' > \"$HOME/home-persist.txt\"; "
            "printf 'artifact-v1' > /workspace/artifacts/artifact-persist.txt",
        )
        _docker("rm", "-f", first_name, timeout=30)

        second_port = _start_worker(
            worker_image,
            second_name,
            workspace_volume=workspace_volume,
            home_volume=home_volume,
            artifacts_dir=artifacts_dir,
        )
        _wait_health(second_port, second_name)
        persisted = _run_command(
            second_port,
            "cat /workspace/scratch-persist.txt; printf '|'; "
            "cat \"$HOME/home-persist.txt\"; printf '|'; "
            "cat /workspace/artifacts/artifact-persist.txt",
        )
        assert persisted == "scratch-v1|home-v1|artifact-v1"
    finally:
        _docker("rm", "-f", first_name, timeout=30)
        _docker("rm", "-f", second_name, timeout=30)
        _docker("volume", "rm", "-f", workspace_volume, timeout=30)
        _docker("volume", "rm", "-f", home_volume, timeout=30)
        shutil.rmtree(work, ignore_errors=True)


def test_install_recipes_and_cache_reuse_persist_across_restart(
    worker_image: str, docker_root: Path
):
    if os.environ.get("WORKER_TEST_DOCKER_NETWORK") != "1":
        pytest.skip(
            "set WORKER_TEST_DOCKER_NETWORK=1 to run package-install smoke checks"
        )
    work = docker_root / f"installs-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    work.mkdir()
    artifacts_dir = work / "artifacts"
    artifacts_dir.mkdir()
    artifacts_dir.chmod(0o777)
    workspace_volume = f"worker-ws-{uuid.uuid4().hex[:8]}"
    home_volume = f"worker-home-{uuid.uuid4().hex[:8]}"
    first_name = f"worker-install-a-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    second_name = f"worker-install-b-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    try:
        port = _start_worker(
            worker_image,
            first_name,
            workspace_volume=workspace_volume,
            home_volume=home_volume,
            artifacts_dir=artifacts_dir,
        )
        _wait_health(port, first_name)
        first_output = _run_command(
            port,
            """
set -eu
pip install --disable-pip-version-check --no-input --no-warn-script-location six
python3 -c 'import six; print("pip-six=" + six.__version__)'
python3 -c 'import six; print("pip-user=" + ("yes" if "/home/worker/.local/" in six.__file__ else "no"))'
test -n "$(find "$HOME/.cache/pip" -type f -print -quit 2>/dev/null)" && echo PIP_CACHE_OK
uv run --with six python -c 'import six; print("uv-six=" + six.__version__)'
test -n "$(find "$HOME/.cache/uv" -type f -print -quit 2>/dev/null)" && echo UV_CACHE_OK
mkdir -p /workspace/npm-work
cd /workspace/npm-work
printf '{"name":"npm-work","private":true,"version":"1.0.0"}\n' > package.json
npm install --no-audit --no-fund is-number
node -e 'console.log("npm-local=" + require("is-number")(5))'
npm install -g --no-audit --no-fund is-number
test -d "$HOME/.local/lib/node_modules/is-number" && echo NPM_GLOBAL_OK
test -n "$(find "$HOME/.npm" -type f -print -quit 2>/dev/null)" && echo NPM_CACHE_OK
""",
            timeout=180.0,
        )
        assert "pip-user=yes\n" in first_output
        assert "PIP_CACHE_OK\n" in first_output
        assert "UV_CACHE_OK\n" in first_output
        assert "npm-local=true\n" in first_output
        assert "NPM_GLOBAL_OK\n" in first_output
        assert "NPM_CACHE_OK\n" in first_output
        _docker("rm", "-f", first_name, timeout=30)

        second_port = _start_worker(
            worker_image,
            second_name,
            workspace_volume=workspace_volume,
            home_volume=home_volume,
            artifacts_dir=artifacts_dir,
        )
        _wait_health(second_port, second_name)
        second_output = _run_command(
            second_port,
            """
set -eu
python3 -c 'import six; print("pip-persisted=" + six.__version__)'
uv run --offline --with six python -c 'import six; print("uv-offline=" + six.__version__)'
rm -rf /workspace/npm-work/node_modules
cd /workspace/npm-work
npm install --offline --no-audit --no-fund is-number
node -e 'console.log("npm-offline=" + require("is-number")(5))'
test -d "$HOME/.local/lib/node_modules/is-number" && echo NPM_GLOBAL_PERSISTED
""",
            timeout=120.0,
        )
        assert "pip-persisted=" in second_output
        assert "uv-offline=" in second_output
        assert "npm-offline=true\n" in second_output
        assert "NPM_GLOBAL_PERSISTED\n" in second_output
    finally:
        _docker("rm", "-f", first_name, timeout=30)
        _docker("rm", "-f", second_name, timeout=30)
        _docker("volume", "rm", "-f", workspace_volume, timeout=30)
        _docker("volume", "rm", "-f", home_volume, timeout=30)
        shutil.rmtree(work, ignore_errors=True)


def test_unwritable_volume_starts_unhealthy_and_rejects_commands(
    worker_image: str, docker_root: Path
):
    work = docker_root / f"unwritable-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    work.mkdir()
    artifacts_dir = work / "artifacts"
    artifacts_dir.mkdir()
    artifacts_dir.chmod(0o555)
    name = f"worker-unwritable-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    workspace_volume = f"worker-ws-{uuid.uuid4().hex[:8]}"
    home_volume = f"worker-home-{uuid.uuid4().hex[:8]}"
    try:
        port = _start_worker(
            worker_image,
            name,
            workspace_volume=workspace_volume,
            home_volume=home_volume,
            artifacts_dir=artifacts_dir,
            artifacts_ro=True,
        )
        response = _wait_health(port, name, expected=503)
        assert response.json() == {"status": "not_ready"}
        assert _docker("inspect", "-f", "{{.State.Running}}", name).stdout.strip() == "true"
        rejected = httpx.post(
            f"http://127.0.0.1:{port}/exec",
            headers=AUTH_HEADERS,
            json={"command": "touch /workspace/should-not-run"},
            timeout=5,
        )
        assert rejected.status_code == 503
        assert rejected.json()["error"]["code"] == "not_ready"
        logs = _docker("logs", name).stderr
        assert "artifacts" in logs
        assert TOKEN not in logs
        assert CREDENTIAL_SECRET not in logs
    finally:
        _cleanup(name, volumes=(workspace_volume, home_volume))
        shutil.rmtree(work, ignore_errors=True)


def test_build_args_configure_worker_uid_and_gid(worker_build_dir: Path):
    image = f"skill-worker-uid-test:{os.getpid()}"
    built = _docker(
        "build",
        "-t",
        image,
        "--build-arg",
        "WORKER_UID=2345",
        "--build-arg",
        "WORKER_GID=2345",
        str(worker_build_dir),
        timeout=900,
    )
    assert built.returncode == 0, built.stderr
    name = f"worker-uid-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    workspace_volume = f"worker-ws-{uuid.uuid4().hex[:8]}"
    home_volume = f"worker-home-{uuid.uuid4().hex[:8]}"
    try:
        port = _start_worker(
            image,
            name,
            workspace_volume=workspace_volume,
            home_volume=home_volume,
        )
        _wait_health(port, name)
        output = _run_command(
            port,
            "id -u; id -g; "
            "stat -c '%u:%g' /workspace /home/worker /workspace/artifacts; "
            "touch /workspace/uid-ok && echo WRITE_OK",
        )
        lines = output.splitlines()
        assert lines[0] == "2345"
        assert lines[1] == "2345"
        assert lines[2:5] == ["2345:2345", "2345:2345", "2345:2345"]
        assert lines[5] == "WRITE_OK"
    finally:
        _cleanup(
            name,
            volumes=(workspace_volume, home_volume),
            image=image,
        )
