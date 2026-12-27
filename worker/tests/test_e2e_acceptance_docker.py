"""Opt-in end-to-end acceptance smoke check for the generic execution worker.

Runs an isolated copy of the root production compose stack (worker-firewall +
worker) with unique project, container prefix, subnet, images and helper
containers. It never touches the long-running production compose project.

Enable with:

    WORKER_TEST_DOCKER=1 uv run --extra dev pytest \
        tests/test_e2e_acceptance_docker.py
    # Add WORKER_TEST_DOCKER_NETWORK=1 for public IPv4 egress and package
    # install/cache-reuse checks.

On snap-confined Docker set WORKER_TEST_DOCKER_DIR to a host path visible to
the Docker daemon (for example a directory under $HOME).
"""

from __future__ import annotations

import ipaddress
import json
import os
import shutil
import socket
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCKER_ENABLED = os.environ.get("WORKER_TEST_DOCKER") == "1"
NETWORK_ENABLED = os.environ.get("WORKER_TEST_DOCKER_NETWORK") == "1"

PWA_SECRET = "e2e-acceptance-pwa-secret-1100"
WORKER_TOKEN = "e2e-acceptance-worker-token-2200-extra"
AGENT_KEY_SECRET = "e2e-acceptance-agent-key-3300"
WORKER_CREDENTIAL_SECRET = "e2e-acceptance-worker-credential-4400"
DEV_WORKER_TOKEN = "e2e-acceptance-dev-token-5500"
DEV_CREDENTIAL_SECRET = "e2e-acceptance-dev-credential-6600"
DEV_PORT = 18002

CLIENT_SCRIPT = r'''
import http.client
import json
import socket
import sys

args = json.loads(sys.argv[1])
action = args["action"]
try:
    if action == "get":
        conn = http.client.HTTPConnection(args["host"], args["port"], timeout=args.get("timeout", 5))
        conn.request("GET", args["path"])
        response = conn.getresponse()
        print("STATUS " + str(response.status), flush=True)
        print(response.read().decode("utf-8", "replace"), flush=True)
    elif action == "exec":
        conn = http.client.HTTPConnection(args["host"], args["port"], timeout=args.get("timeout", 30))
        body = json.dumps(args["payload"])
        headers = {"Content-Type": "application/json"}
        if args.get("token"):
            headers["Authorization"] = "Bearer " + args["token"]
        conn.request("POST", "/exec", body=body, headers=headers)
        response = conn.getresponse()
        print("STATUS " + str(response.status), flush=True)
        if response.status == 200:
            while True:
                line = response.readline()
                if not line:
                    break
                sys.stdout.write(line.decode("utf-8", "replace"))
                sys.stdout.flush()
        else:
            print(response.read().decode("utf-8", "replace"), flush=True)
    elif action == "disconnect":
        conn = http.client.HTTPConnection(args["host"], args["port"], timeout=args.get("timeout", 10))
        body = json.dumps(args["payload"])
        headers = {
            "Content-Type": "application/json",
            "Authorization": "Bearer " + args["token"],
        }
        conn.request("POST", "/exec", body=body, headers=headers)
        response = conn.getresponse()
        print("STATUS " + str(response.status), flush=True)
        marker = args.get("marker", "spawned")
        marker_bytes = marker.encode() if isinstance(marker, str) else marker
        while True:
            line = response.readline()
            if not line:
                break
            if marker_bytes in line:
                break
        sock = conn.sock
        try:
            if sock is not None:
                sock.shutdown(socket.SHUT_RDWR)
                sock.close()
        except OSError:
            pass
        conn.close()
        print("CLOSED", flush=True)
    elif action == "connect":
        try:
            sock = socket.create_connection((args["host"], args["port"]), timeout=args.get("timeout", 2))
        except OSError as exc:
            print("BLOCKED " + type(exc).__name__, flush=True)
        else:
            sock.close()
            print("CONNECTED", flush=True)
    elif action == "resolve":
        try:
            print("ADDR " + socket.gethostbyname(args["name"]), flush=True)
        except OSError as exc:
            print("NODNS " + type(exc).__name__, flush=True)
except Exception as exc:
    print("ERROR " + type(exc).__name__ + ": " + str(exc), flush=True)
    raise
'''


def _docker(
    *args: str,
    timeout: int = 120,
    check: bool = False,
    cwd: Path | None = None,
    input_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["docker", *args],
        input=input_text,
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=str(cwd) if cwd is not None else None,
    )
    if check and result.returncode != 0:
        raise AssertionError(
            f"docker command failed ({result.returncode}): {args[:3]}: {result.stderr}"
        )
    return result


def _compose_raw(
    project_dir: Path,
    project: str,
    files: list[Path],
    args: list[str],
    *,
    env: dict[str, str],
    timeout: int = 300,
) -> subprocess.CompletedProcess[str]:
    command = ["docker", "compose", "-p", project]
    for file in files:
        command += ["-f", str(file)]
    command += args
    return subprocess.run(
        command,
        cwd=str(project_dir),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _compose(
    stack: "E2EStack",
    *args: str,
    env: dict[str, str] | None = None,
    timeout: int = 300,
    include_override: bool = True,
) -> subprocess.CompletedProcess[str]:
    files = [stack.project_dir / "docker-compose.yml"]
    if stack.override_file is not None and include_override:
        files.append(stack.override_file)
    return _compose_raw(
        stack.project_dir,
        stack.project,
        files,
        list(args),
        env=stack.env if env is None else env,
        timeout=timeout,
    )


def _client_args(
    stack: "E2EStack",
    helper: str,
    args: dict,
    *,
    timeout: int = 40,
) -> subprocess.CompletedProcess[str]:
    return _docker(
        "exec",
        "-i",
        helper,
        "python3",
        "-",
        json.dumps(args),
        timeout=timeout,
        input_text=CLIENT_SCRIPT,
    )


def _exec_events(
    stack: "E2EStack",
    command: str,
    *,
    token: str | None = WORKER_TOKEN,
    request_timeout: float | None = None,
    http_timeout: int = 40,
) -> tuple[int, list[dict], str]:
    payload: dict = {"command": command}
    if request_timeout is not None:
        payload["timeout"] = request_timeout
    result = _client_args(
        stack,
        stack.helper,
        {
            "action": "exec",
            "host": stack.firewall_ip,
            "port": 8787,
            "token": token,
            "payload": payload,
            "timeout": http_timeout,
        },
        timeout=http_timeout + 10,
    )
    lines = result.stdout.splitlines()
    assert lines, f"no client output; stderr={result.stderr!r}"
    assert lines[0].startswith("STATUS "), lines[0]
    status = int(lines[0].split(" ", 1)[1])
    events: list[dict] = []
    if status == 200:
        for line in lines[1:]:
            if line.strip():
                events.append(json.loads(line))
        body = ""
    else:
        body = "\n".join(lines[1:])
    return status, events, body


def _output_text(events: list[dict]) -> str:
    return "".join(
        event["data"] for event in events if event.get("type") == "output"
    )


def _terminal(events: list[dict]) -> list[dict]:
    return [event for event in events if event.get("type") in {"exit", "error"}]


def _run_ok(
    stack: "E2EStack",
    command: str,
    *,
    http_timeout: int = 40,
    request_timeout: float | None = None,
) -> str:
    status, events, body = _exec_events(
        stack,
        command,
        request_timeout=request_timeout,
        http_timeout=http_timeout,
    )
    assert status == 200, body
    assert events[0] == {"type": "started"}, events[:2]
    assert _terminal(events) == [{"type": "exit", "exit_code": 0}], _terminal(events)
    return _output_text(events)


def _wait_until(predicate, timeout: float, message: str):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(0.1)
    raise AssertionError(f"timed out waiting for {message}; last={last!r}")


def _worker_healthy(stack: "E2EStack") -> bool:
    try:
        result = _client_args(
            stack,
            stack.helper,
            {
                "action": "get",
                "host": stack.firewall_ip,
                "port": 8787,
                "path": "/healthz",
                "timeout": 2,
            },
            timeout=6,
        )
    except subprocess.TimeoutExpired:
        return False
    return result.stdout.startswith("STATUS 200")


def _restart_worker(stack: "E2EStack") -> None:
    _docker("restart", stack.worker_name, check=True, timeout=60)
    _wait_until(
        lambda: _worker_healthy(stack),
        timeout=45,
        message="worker health after restart",
    )


def _assert_stable(path: Path, seconds: float = 1.2) -> None:
    size = path.stat().st_size if path.exists() else 0
    assert size > 0, f"{path} never received writes"
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        time.sleep(0.1)
        current = path.stat().st_size if path.exists() else 0
        assert current == size, f"{path} kept growing after cleanup ({size} -> {current})"
    size = path.stat().st_size if path.exists() else 0
    time.sleep(0.5)
    current = path.stat().st_size if path.exists() else 0
    assert current == size, f"{path} resumed after cleanup ({size} -> {current})"


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _pick_control_subnet() -> str:
    used = []
    for network_id in _docker("network", "ls", "-q").stdout.split():
        result = _docker(
            "network",
            "inspect",
            "-f",
            "{{range .IPAM.Config}}{{.Subnet}} {{end}}",
            network_id,
            timeout=10,
        )
        for token in result.stdout.split():
            try:
                used.append(ipaddress.ip_network(token, strict=False))
            except ValueError:
                pass
    for second in (29, 28, 27, 26):
        for third in range(200, 250):
            candidate = ipaddress.ip_network(f"172.{second}.{third}.0/24")
            if not any(candidate.overlaps(network) for network in used):
                return str(candidate)
    raise AssertionError("could not find an unused subnet for e2e worker test")


@dataclass
class E2EStack:
    project_dir: Path
    project: str
    prefix: str
    env: dict[str, str]
    subnet: str
    agent_ip: str
    firewall_ip: str
    helper: str
    worker_image: str
    firewall_image: str
    override_file: Path | None = None

    @property
    def firewall_name(self) -> str:
        return f"{self.prefix}-worker-firewall"

    @property
    def worker_name(self) -> str:
        return f"{self.prefix}-worker"

    @property
    def control_network(self) -> str:
        return f"{self.project}_worker-control"

    @property
    def egress_network(self) -> str:
        return f"{self.project}_worker-egress"

    @property
    def artifacts_dir(self) -> Path:
        return self.project_dir / "workspace" / "artifacts"

    @property
    def skills_dir(self) -> Path:
        return self.project_dir / "workspace" / "skills"


def _copy_project_inputs(project_dir: Path) -> None:
    for name in ("docker-compose.yml", "compose.dev.yaml"):
        shutil.copy2(REPO_ROOT / name, project_dir / name)
    worker_src = REPO_ROOT / "worker"
    worker_dst = project_dir / "worker"
    worker_dst.mkdir()
    for name in ("Dockerfile", ".dockerignore", "pyproject.toml", "uv.lock", "README.md"):
        shutil.copy2(worker_src / name, worker_dst / name)
    shutil.copytree(
        worker_src / "src",
        worker_dst / "src",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    shutil.copytree(
        worker_src / "firewall",
        worker_dst / "firewall",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    workspace = project_dir / "workspace"
    workspace.mkdir()
    for name in ("skills", "bin", "artifacts"):
        shutil.copytree(REPO_ROOT / "workspace" / name, workspace / name)
    artifacts = workspace / "artifacts"
    artifacts.mkdir(exist_ok=True)
    for root, _dirs, files in os.walk(artifacts):
        os.chmod(root, 0o777)
        for filename in files:
            os.chmod(Path(root) / filename, 0o666)


def _write_override(stack: E2EStack, *, reset_security_opt: bool) -> None:
    assert stack.override_file is not None
    lines = [
        "services:",
        "  worker:",
        f"    image: {stack.worker_image}",
    ]
    if reset_security_opt:
        lines.append("    security_opt: !reset []")
    lines += [
        "  worker-firewall:",
        f"    image: {stack.firewall_image}",
    ]
    if reset_security_opt:
        lines.append("    security_opt: !reset []")
    stack.override_file.write_text("\n".join(lines) + "\n")


@pytest.fixture(scope="module")
def stack(tmp_path_factory):
    if not DOCKER_ENABLED:
        pytest.skip("set WORKER_TEST_DOCKER=1 to run e2e acceptance container tests")
    if shutil.which("docker") is None:
        pytest.skip("docker CLI is unavailable")
    check = _docker("info", "--format", "{{.ServerVersion}}", timeout=15)
    if check.returncode != 0:
        pytest.skip("docker daemon is unavailable")
    base = Path(
        os.environ.get(
            "WORKER_TEST_DOCKER_DIR",
            str(tmp_path_factory.mktemp("worker-e2e-docker")),
        )
    )
    base.mkdir(parents=True, exist_ok=True)
    suffix = uuid.uuid4().hex[:8]
    project_dir = base / f"e2e-{os.getpid()}-{suffix}"
    project_dir.mkdir()
    _copy_project_inputs(project_dir)
    project = f"e2etest{suffix}"
    prefix = f"e2etest{suffix}"
    subnet = _pick_control_subnet()
    base_prefix = subnet.rsplit(".", 1)[0]
    agent_ip = f"{base_prefix}.2"
    firewall_ip = f"{base_prefix}.10"
    env = os.environ.copy()
    env.pop("WORKER_URL", None)
    env.update(
        {
            "AGENT_CONTAINER_PREFIX": prefix,
            "PWA_AUTH_TOKEN": PWA_SECRET,
            "WORKER_AUTH_TOKEN": WORKER_TOKEN,
            "OPENAI_API_KEY": AGENT_KEY_SECRET,
            "OPENROUTER_API_KEY": AGENT_KEY_SECRET,
            "WORKER_CREDENTIALS": json.dumps(
                {"OPENROUTER_API_KEY": WORKER_CREDENTIAL_SECRET}
            ),
            "WORKER_CONTROL_SUBNET": subnet,
            "WORKER_CONTROL_AGENT_IP": agent_ip,
            "WORKER_CONTROL_WORKER_IP": firewall_ip,
            "WORKER_FIREWALL_LEASE_MAX_AGE_SECONDS": "4",
            "WORKER_FIREWALL_LEASE_REFRESH_SECONDS": "1",
            "WORKER_FIREWALL_LEASE_CHECK_INTERVAL_SECONDS": "0.2",
            "WORKER_FIREWALL_STARTUP_TIMEOUT_SECONDS": "15",
            "WORKER_TERMINATE_GRACE_SECONDS": "0.3",
            "WORKER_CLEANUP_VERIFY_TIMEOUT_SECONDS": "1.0",
        }
    )
    stack = E2EStack(
        project_dir=project_dir,
        project=project,
        prefix=prefix,
        env=env,
        subnet=subnet,
        agent_ip=agent_ip,
        firewall_ip=firewall_ip,
        helper=f"{prefix}-helper",
        worker_image=f"skill-worker-e2e-{suffix}:local",
        firewall_image=f"skill-worker-firewall-e2e-{suffix}:local",
    )
    stack.override_file = project_dir / "compose.e2e-override.yaml"
    _write_override(stack, reset_security_opt=False)
    helper_started = False
    try:
        built = _compose(stack, "build", "worker-firewall", "worker", timeout=900)
        assert built.returncode == 0, f"failed to build worker/firewall: {built.stderr}"
        probe = _docker(
            "run",
            "--rm",
            "--network",
            "none",
            "--security-opt",
            "no-new-privileges:true",
            stack.firewall_image,
            "python",
            "-c",
            "pass",
            timeout=30,
        )
        if probe.returncode != 0:
            _write_override(stack, reset_security_opt=True)
        up = _compose(stack, "up", "-d", "worker-firewall", "worker", timeout=180)
        assert up.returncode == 0, f"failed to start worker/firewall: {up.stderr}"
        helper_result = _docker(
            "run",
            "-d",
            "--rm",
            "--name",
            stack.helper,
            "--network",
            stack.control_network,
            "--ip",
            agent_ip,
            stack.worker_image,
            "python3",
            "-c",
            "import time; time.sleep(3600)",
            timeout=30,
        )
        assert helper_result.returncode == 0, helper_result.stderr
        helper_started = True
        _wait_until(
            lambda: _docker(
                "inspect",
                "-f",
                "{{.State.Health.Status}}",
                stack.firewall_name,
                timeout=5,
            ).stdout.strip()
            == "healthy",
            timeout=30,
            message="firewall health before worker readiness",
        )
        _wait_until(
            lambda: _worker_healthy(stack),
            timeout=40,
            message="worker health via agent control path",
        )
        yield stack
    finally:
        if helper_started:
            _docker("rm", "-f", stack.helper, timeout=30)
        _compose(stack, "down", "-v", "--remove-orphans", timeout=120)
        _docker("rmi", "-f", stack.worker_image, stack.firewall_image, timeout=120)
        shutil.rmtree(project_dir, ignore_errors=True)


def _service_networks(service: dict) -> set[str]:
    networks = service.get("networks")
    if isinstance(networks, dict):
        return set(networks)
    if isinstance(networks, list):
        return set(networks)
    return set()


def _service_volumes(service: dict) -> dict[str, bool]:
    mounts: dict[str, bool] = {}
    for item in service.get("volumes") or []:
        if isinstance(item, dict):
            mounts[str(item.get("target", ""))] = item.get("read_only") is True
        else:
            parts = str(item).split(":")
            target = parts[1] if len(parts) > 1 else ""
            mounts[target] = len(parts) > 2 and "ro" in parts[2].split(",")
    return mounts


def test_e2e_unrelated_commands_two_workflows_mounts_and_scratch_persistence(
    stack: E2EStack,
):
    stack.artifacts_dir.mkdir(parents=True, exist_ok=True)
    (stack.artifacts_dir / "e2e-staged-input.json").write_text(
        json.dumps(
            {
                "records": [
                    {"name": "beta", "score": 2},
                    {"name": "alpha", "score": 5},
                    {"name": "gamma", "score": 1},
                ]
            }
        )
        + "\n"
    )

    unrelated = _run_ok(
        stack,
        """
set -eu
printf 'bash-pipeline:'; printf 'gamma\\nalpha\\nbeta\\n' | sort | tr '\\n' ','; echo
printf 'python:'; python3 -c 'import json; print(json.dumps({"sum": sum(range(5))}))'
printf 'node:'; node -e 'console.log(JSON.stringify({n: 21 * 2}))'
printf 'ffmpeg:'; ffmpeg -version | head -1
printf 'jq:'; printf '{"a":1}' | jq -r '.a'
printf 'git:'; git --version
printf 'word-count:'; printf 'one two three\\n' | word-count | awk '{print $1}'
printf 'toolchain:'; for c in bash python3 pip uv node npm npx ffmpeg git curl jq make gcc; do command -v "$c" >/dev/null || { echo "missing:$c"; exit 1; }; done; echo all-present
printf 'artifact-stage:'; cat /workspace/artifacts/e2e-staged-input.json | jq -r '.records | length'
""",
    )
    assert "bash-pipeline:alpha,beta,gamma," in unrelated
    assert 'python:{"sum": 10}' in unrelated
    assert 'node:{"n":42}' in unrelated
    assert "ffmpeg:ffmpeg version" in unrelated
    assert "jq:1\n" in unrelated
    assert "git:git version" in unrelated
    assert "word-count:3\n" in unrelated
    assert "toolchain:all-present\n" in unrelated
    assert "artifact-stage:3\n" in unrelated

    # Synthetic skill workflow 1: media generation, conversion, analysis and
    # an artifact deliverable, built across two commands with persistent
    # worker scratch between them.
    media_step1 = _run_ok(
        stack,
        """
set -eu
mkdir -p /workspace/workflows/media
ffmpeg -hide_banner -loglevel error -f lavfi -i sine=frequency=440:duration=0.5 -ar 16000 /workspace/workflows/media/tone.wav
python3 - <<'PY'
import json, pathlib, wave
p = pathlib.Path('/workspace/workflows/media/tone.wav')
with wave.open(str(p), 'rb') as w:
    frames = w.getnframes()
    rate = w.getframerate()
    channels = w.getnchannels()
meta = {"frames": frames, "rate": rate, "channels": channels, "duration": frames / rate}
pathlib.Path('/workspace/workflows/media/metadata.json').write_text(json.dumps(meta))
print("media-step1", frames, rate, channels)
PY
""",
        http_timeout=60,
    )
    assert "media-step1 8000 16000 1" in media_step1

    media_step2 = _run_ok(
        stack,
        """
set -eu
cd /workspace/workflows/media
ffmpeg -hide_banner -loglevel error -i tone.wav -ar 8000 tone-8k.wav
python3 - <<'PY'
import json, pathlib, wave
meta = json.loads(pathlib.Path('/workspace/workflows/media/metadata.json').read_text())
with wave.open('/workspace/workflows/media/tone-8k.wav', 'rb') as w:
    converted_frames = w.getnframes()
    converted_rate = w.getframerate()
report = dict(meta)
report.update({"converted_frames": converted_frames, "converted_rate": converted_rate})
pathlib.Path('/workspace/artifacts/e2e-media-report.json').write_text(
    json.dumps(report, indent=2) + "\\n"
)
print("media-step2", round(report["duration"], 1), converted_rate)
PY
""",
        http_timeout=60,
    )
    assert "media-step2 0.5 8000" in media_step2
    media_artifact = json.loads(
        (stack.artifacts_dir / "e2e-media-report.json").read_text()
    )
    assert media_artifact["rate"] == 16000
    assert media_artifact["converted_rate"] == 8000
    assert media_artifact["channels"] == 1
    assert abs(media_artifact["duration"] - 0.5) < 0.01

    # Synthetic skill workflow 2: consume a staged input, build a candidate
    # skill in worker artifacts, promote it locally into read-only skills, then
    # execute it in the worker and write a ranked report artifact.
    data_step1 = _run_ok(
        stack,
        """
set -eu
mkdir -p /workspace/workflows/data /workspace/artifacts/candidate-e2e-skill/scripts
python3 - <<'PY'
import json, pathlib
data = json.loads(pathlib.Path('/workspace/artifacts/e2e-staged-input.json').read_text())
cleaned = sorted(data["records"], key=lambda row: row["name"])
pathlib.Path('/workspace/workflows/data/cleaned.json').write_text(json.dumps(cleaned))
skill = pathlib.Path('/workspace/artifacts/candidate-e2e-skill')
(skill / 'SKILL.md').write_text(
    "---\\nname: candidate-e2e-skill\\n"
    "description: Rank staged JSON records by score.\\n---\\n\\n"
    "# candidate-e2e-skill\\n\\nRun scripts/rank.py <input> <output>.\\n"
)
(skill / 'scripts' / 'rank.py').write_text(
    "import json, pathlib, sys\\n"
    "rows = json.loads(pathlib.Path(sys.argv[1]).read_text())\\n"
    "ranked = sorted(rows, key=lambda row: (-row['score'], row['name']))\\n"
    "pathlib.Path(sys.argv[2]).write_text(json.dumps(ranked, indent=2) + '\\\\n')\\n"
    "print('ranked', len(ranked))\\n"
)
print("data-step1", len(cleaned))
PY
""",
    )
    assert "data-step1 3" in data_step1
    candidate = stack.artifacts_dir / "candidate-e2e-skill"
    assert (candidate / "SKILL.md").is_file()
    assert (candidate / "scripts" / "rank.py").is_file()
    shutil.copytree(candidate, stack.skills_dir / "candidate-e2e-skill")

    data_step2 = _run_ok(
        stack,
        """
set -eu
python3 /workspace/skills/candidate-e2e-skill/scripts/rank.py /workspace/workflows/data/cleaned.json /workspace/artifacts/e2e-ranked-report.json
if touch /workspace/skills/candidate-e2e-skill/SKILL.md 2>/dev/null; then echo SKILL_WRITABLE; else echo SKILL_READONLY; fi
if touch /workspace/bin/e2e-evil 2>/dev/null; then echo BIN_WRITABLE; else echo BIN_READONLY; fi
cat /workspace/artifacts/e2e-ranked-report.json
""",
    )
    assert "ranked 3\n" in data_step2
    assert "SKILL_READONLY\n" in data_step2
    assert "BIN_READONLY\n" in data_step2
    assert "SKILL_WRITABLE" not in data_step2
    assert "BIN_WRITABLE" not in data_step2
    ranked = json.loads((stack.artifacts_dir / "e2e-ranked-report.json").read_text())
    assert [row["name"] for row in ranked] == ["alpha", "beta", "gamma"]
    assert [row["score"] for row in ranked] == [5, 2, 1]

    # Scratch, home and shared artifacts persist across a worker restart; the
    # promoted skill remains visible read-only.
    _run_ok(
        stack,
        """
set -eu
printf 'scratch-v1' > /workspace/workflows/scratch-marker.txt
printf 'home-v1' > "$HOME/home-marker.txt"
printf 'artifact-v1' > /workspace/artifacts/e2e-artifact-marker.txt
""",
    )
    _restart_worker(stack)
    persisted = _run_ok(
        stack,
        """
set -eu
printf 'scratch='; cat /workspace/workflows/scratch-marker.txt; echo
printf 'home='; cat "$HOME/home-marker.txt"; echo
printf 'artifact='; cat /workspace/artifacts/e2e-artifact-marker.txt; echo
cat /workspace/skills/candidate-e2e-skill/scripts/rank.py >/dev/null && echo PROMOTED_READABLE
if touch /workspace/skills/candidate-e2e-skill/SKILL.md 2>/dev/null; then echo SKILL_WRITABLE; else echo SKILL_READONLY; fi
""",
    )
    assert "scratch=scratch-v1\n" in persisted
    assert "home=home-v1\n" in persisted
    assert "artifact=artifact-v1\n" in persisted
    assert "PROMOTED_READABLE\n" in persisted
    assert "SKILL_READONLY\n" in persisted
    assert "SKILL_WRITABLE" not in persisted
    assert (stack.artifacts_dir / "e2e-artifact-marker.txt").read_text() == "artifact-v1"


def test_e2e_install_recipes_and_cache_reuse(stack: E2EStack):
    if not NETWORK_ENABLED:
        pytest.skip(
            "set WORKER_TEST_DOCKER_NETWORK=1 to run pip/uv/npm install smoke checks"
        )
    first = _run_ok(
        stack,
        """
set -eu
mkdir -p /workspace/workflows/installs
cd /workspace/workflows/installs
pip install --disable-pip-version-check --no-input --no-warn-script-location six
python3 -c 'import six; print("pip-six=" + six.__version__)'
python3 -c 'import six; print("pip-user=" + ("yes" if "/home/worker/.local/" in six.__file__ else "no"))'
test -n "$(find "$HOME/.cache/pip" -type f -print -quit 2>/dev/null)" && echo PIP_CACHE_OK
uv run --with six python -c 'import six; print("uv-six=" + six.__version__)'
test -n "$(find "$HOME/.cache/uv" -type f -print -quit 2>/dev/null)" && echo UV_CACHE_OK
printf '{"name":"npm-work","private":true,"version":"1.0.0"}\\n' > package.json
npm install --no-audit --no-fund is-number
node -e 'console.log("npm-local=" + require("is-number")(5))'
npm install -g --no-audit --no-fund is-number
test -d "$HOME/.local/lib/node_modules/is-number" && echo NPM_GLOBAL_OK
test -n "$(find "$HOME/.npm" -type f -print -quit 2>/dev/null)" && echo NPM_CACHE_OK
printf 'scratch-install' > /workspace/workflows/installs/scratch-marker
printf 'home-install' > "$HOME/home-install-marker"
""",
        http_timeout=240,
    )
    assert "pip-six=" in first
    assert "pip-user=yes\n" in first
    assert "PIP_CACHE_OK\n" in first
    assert "uv-six=" in first
    assert "UV_CACHE_OK\n" in first
    assert "npm-local=true\n" in first
    assert "NPM_GLOBAL_OK\n" in first
    assert "NPM_CACHE_OK\n" in first

    _restart_worker(stack)
    second = _run_ok(
        stack,
        """
set -eu
python3 -c 'import six; print("pip-persisted=" + six.__version__)'
uv run --offline --with six python -c 'import six; print("uv-offline=" + six.__version__)'
cd /workspace/workflows/installs
rm -rf node_modules
npm install --offline --no-audit --no-fund is-number
node -e 'console.log("npm-offline=" + require("is-number")(5))'
test -d "$HOME/.local/lib/node_modules/is-number" && echo NPM_GLOBAL_PERSISTED
test "$(cat /workspace/workflows/installs/scratch-marker)" = scratch-install && echo SCRATCH_PERSISTED
test "$(cat "$HOME/home-install-marker")" = home-install && echo HOME_PERSISTED
""",
        http_timeout=180,
    )
    assert "pip-persisted=" in second
    assert "uv-offline=" in second
    assert "npm-offline=true\n" in second
    assert "NPM_GLOBAL_PERSISTED\n" in second
    assert "SCRATCH_PERSISTED\n" in second
    assert "HOME_PERSISTED\n" in second


def test_e2e_isolation_environment_redaction_auth_and_logs(stack: E2EStack):
    # Missing/wrong/PWA tokens are rejected before anything starts.
    for bad_token in (None, "wrong-token", PWA_SECRET):
        status, events, body = _exec_events(
            stack,
            "touch /workspace/artifacts/e2e-unauthorized-marker",
            token=bad_token,
        )
        assert status == 401
        assert events == []
        assert json.loads(body)["error"]["code"] == "unauthorized"
        for secret in (WORKER_TOKEN, PWA_SECRET, WORKER_CREDENTIAL_SECRET):
            assert secret not in body
    assert not (stack.artifacts_dir / "e2e-unauthorized-marker").exists()

    command = """
set +e
printf 'self-uid=%s\\n' "$(id -u)"
printf 'command-capeff=%s\\n' "$(awk '/^CapEff:/{print $2}' /proc/self/status)"
printf 'command-no-new-privs=%s\\n' "$(awk '/^NoNewPrivs:/{print $2}' /proc/self/status)"
printf 'control-uid=%s\\n' "$(awk '/^Uid:/{print $2}' /proc/1/status)"
printf 'control-no-new-privs=%s\\n' "$(awk '/^NoNewPrivs:/{print $2}' /proc/1/status)"
if cat /proc/1/environ >/dev/null 2>&1; then echo READ_CONTROL_ENVIRON; else echo DENIED_CONTROL_ENVIRON; fi
if cat /proc/1/mem >/dev/null 2>&1; then echo READ_CONTROL_MEM; else echo DENIED_CONTROL_MEM; fi
if ls /proc/1/fd >/dev/null 2>&1; then echo READ_CONTROL_FD; else echo DENIED_CONTROL_FD; fi
if kill -0 1 2>/dev/null; then echo CAN_SIGNAL_CONTROL; else echo CANNOT_SIGNAL_CONTROL; fi
if kill -TERM 1 2>/dev/null; then echo SENT_SIGNAL_CONTROL; else echo CANNOT_SIGNAL_CONTROL_TERM; fi
needle=$(printf 'skill_worker%crunner' .)
RUNNER_PID=""
for p in /proc/[0-9]*; do
  pid=${p#/proc/}
  [ "$pid" = "$$" ] && continue
  args=$(tr '\\0' ' ' < "$p/cmdline" 2>/dev/null) || continue
  case "$args" in *"$needle"*) RUNNER_PID="$pid"; break ;; esac
done
printf 'runner-pid=%s\\n' "${RUNNER_PID:-missing}"
if [ -n "$RUNNER_PID" ] && cat "/proc/$RUNNER_PID/environ" >/dev/null 2>&1; then echo READ_RUNNER_ENVIRON; else echo DENIED_RUNNER_ENVIRON; fi
if [ -n "$RUNNER_PID" ] && ls "/proc/$RUNNER_PID/fd" >/dev/null 2>&1; then echo READ_RUNNER_FD; else echo DENIED_RUNNER_FD; fi
for fd in /proc/self/fd/*; do
  target=$(readlink "$fd" 2>/dev/null) || continue
  case "$target" in socket:*) echo "COMMAND_HAS_SOCKET_FD:$target" ;; esac
done
if touch /etc/e2e-should-fail 2>/dev/null; then echo ROOTFS_WRITABLE; else echo ROOTFS_READONLY; fi
touch /tmp/e2e-ok && echo TMP_WRITABLE
for p in /data /workspace/extensions /workspace/soul.md; do
  if [ -e "$p" ]; then echo "LEAK:$p"; fi
done
printf 'pwa=%s\\n' "${PWA_AUTH_TOKEN:-absent}"
printf 'openai=%s\\n' "${OPENAI_API_KEY:-absent}"
printf 'worker-token-env=%s\\n' "${WORKER_AUTH_TOKEN:-absent}"
printf 'credentials-json=%s\\n' "${WORKER_CREDENTIALS:-absent}"
printf 'cred-len=%s\\n' "${#OPENROUTER_API_KEY}"
printf 'cred-match=%s\\n' "$([ "${OPENROUTER_API_KEY:-}" = "$(printf 'vendor-worker-credential-value-1234567890')" ] && echo yes || echo no)"
printf 'noauth='; python3 - <<'PY'
import json, urllib.error, urllib.request
request = urllib.request.Request(
    "http://127.0.0.1:8787/exec",
    data=json.dumps({"command": "touch /workspace/artifacts/e2e-should-not-run"}).encode(),
    headers={"Content-Type": "application/json"},
)
try:
    urllib.request.urlopen(request, timeout=5)
    print("unexpected-ok")
except urllib.error.HTTPError as exc:
    print(exc.code)
PY
printf 'cred-redact='; printf '%s' "${OPENROUTER_API_KEY:0:11}"; sleep 0.2; printf '%s\\n' "${OPENROUTER_API_KEY:11}"
printf 'token-redact='; printf '%s' 'e2e-acceptance-work'; sleep 0.2; printf '%s\\n' 'er-token-2200-extra'
printf 'e2e-unique-output-marker-%s\\n' "$(date +%s)"
"""
    # Replace the credential compare with the actual configured worker value
    # so the command proves the worker-scoped value is used.
    command = command.replace(
        "vendor-worker-credential-value-1234567890",
        WORKER_CREDENTIAL_SECRET,
    )
    output = _run_ok(stack, command)
    assert "self-uid=1000\n" in output
    assert "command-capeff=0000000000000000\n" in output
    assert "command-no-new-privs=1\n" in output
    assert "control-uid=10001\n" in output
    assert "control-no-new-privs=1\n" in output
    assert "DENIED_CONTROL_ENVIRON\n" in output
    assert "DENIED_CONTROL_MEM\n" in output
    assert "DENIED_CONTROL_FD\n" in output
    assert "DENIED_RUNNER_ENVIRON\n" in output
    assert "DENIED_RUNNER_FD\n" in output
    assert "CAN_SIGNAL_CONTROL" not in output
    assert "SENT_SIGNAL_CONTROL" not in output
    assert "COMMAND_HAS_SOCKET_FD" not in output
    assert "ROOTFS_READONLY\n" in output
    assert "ROOTFS_WRITABLE" not in output
    assert "TMP_WRITABLE\n" in output
    assert "LEAK:" not in output
    assert "pwa=absent\n" in output
    assert "openai=absent\n" in output
    assert "worker-token-env=absent\n" in output
    assert "credentials-json=absent\n" in output
    assert f"cred-len={len(WORKER_CREDENTIAL_SECRET)}\n" in output
    assert "cred-match=yes\n" in output
    assert "noauth=401\n" in output
    assert "cred-redact=[REDACTED]\n" in output
    assert "token-redact=[REDACTED]\n" in output
    for secret in (
        PWA_SECRET,
        WORKER_TOKEN,
        AGENT_KEY_SECRET,
        WORKER_CREDENTIAL_SECRET,
    ):
        assert secret not in output
    assert not (stack.artifacts_dir / "e2e-should-not-run").exists()
    assert "e2e-unique-output-marker-" in output

    worker_inspect = json.loads(
        _docker("inspect", stack.worker_name, check=True).stdout
    )[0]
    worker_env = worker_inspect["Config"]["Env"]
    assert any(item == f"WORKER_AUTH_TOKEN={WORKER_TOKEN}" for item in worker_env)
    assert any(
        item
        == f"WORKER_CREDENTIALS={json.dumps({'OPENROUTER_API_KEY': WORKER_CREDENTIAL_SECRET})}"
        for item in worker_env
    )
    for forbidden in (PWA_SECRET, AGENT_KEY_SECRET):
        assert not any(forbidden in item for item in worker_env)
    worker_host = worker_inspect["HostConfig"]
    assert worker_host["ReadonlyRootfs"] is True
    assert "ALL" in worker_host["CapDrop"]
    assert {
        cap.removeprefix("CAP_") for cap in worker_host["CapAdd"]
    } == {"SETUID", "SETGID"}
    assert not worker_host.get("PortBindings")

    firewall_inspect = json.loads(
        _docker("inspect", stack.firewall_name, check=True).stdout
    )[0]
    firewall_env = firewall_inspect["Config"]["Env"]
    for forbidden in (
        PWA_SECRET,
        WORKER_TOKEN,
        AGENT_KEY_SECRET,
        WORKER_CREDENTIAL_SECRET,
    ):
        assert not any(forbidden in item for item in firewall_env)
    for secret in (
        PWA_SECRET,
        WORKER_TOKEN,
        AGENT_KEY_SECRET,
        WORKER_CREDENTIAL_SECRET,
        "e2e-unique-output-marker-",
    ):
        logs = _docker("logs", stack.worker_name, timeout=10)
        combined = logs.stdout + logs.stderr
        assert secret not in combined
        fw_logs = _docker("logs", stack.firewall_name, timeout=10)
        fw_combined = fw_logs.stdout + fw_logs.stderr
        assert secret not in fw_combined


def test_e2e_network_blocked_and_allowed_paths(stack: E2EStack):
    firewall_inspect = json.loads(
        _docker("inspect", stack.firewall_name, check=True).stdout
    )[0]
    firewall_host = firewall_inspect["HostConfig"]
    assert firewall_host["ReadonlyRootfs"] is True
    assert "ALL" in firewall_host["CapDrop"]
    assert {cap.removeprefix("CAP_") for cap in firewall_host["CapAdd"]} == {
        "NET_ADMIN"
    }
    assert not firewall_host.get("PortBindings")
    worker_inspect = json.loads(
        _docker("inspect", stack.worker_name, check=True).stdout
    )[0]
    assert worker_inspect["HostConfig"]["NetworkMode"].startswith("container:")
    assert set(firewall_inspect["NetworkSettings"]["Networks"]) == {
        stack.control_network,
        stack.egress_network,
    }

    resolved = _client_args(
        stack,
        stack.helper,
        {"action": "resolve", "name": "worker"},
    )
    assert resolved.stdout.strip() == f"ADDR {stack.firewall_ip}"

    healthcheck = _docker(
        "exec",
        stack.firewall_name,
        "python",
        "-I",
        "/opt/firewall/entrypoint.py",
        "healthcheck",
        timeout=10,
    )
    assert healthcheck.returncode == 0, healthcheck.stderr
    assert _run_ok(stack, "test -f /run/worker-firewall/lease.json && echo LEASE_PRESENT").strip() == "LEASE_PRESENT"
    rules = _docker("exec", stack.firewall_name, "iptables", "-S", check=True).stdout
    assert "-P INPUT DROP" in rules
    assert "-P OUTPUT DROP" in rules
    assert "-A WORKER-OUTPUT -d 10.0.0.0/8" in rules
    assert "-A WORKER-OUTPUT -d 169.254.0.0/16" in rules
    v6_rules = _docker("exec", stack.firewall_name, "ip6tables", "-S", check=True).stdout
    assert "-P INPUT DROP" in v6_rules
    assert "-P OUTPUT DROP" in v6_rules
    assert "-A INPUT -i lo -j ACCEPT" in v6_rules
    assert "-A OUTPUT -o lo -j ACCEPT" in v6_rules

    # Only the configured agent control IP may open the control port.
    intruder = f"{stack.prefix}-intruder"
    intruder_ip = f"{stack.subnet.rsplit('.', 1)[0]}.20"
    try:
        _docker(
            "run",
            "-d",
            "--rm",
            "--name",
            intruder,
            "--network",
            stack.control_network,
            "--ip",
            intruder_ip,
            stack.worker_image,
            "python3",
            "-c",
            "import time; time.sleep(3600)",
            check=True,
            timeout=30,
        )
        blocked = _client_args(
            stack,
            intruder,
            {
                "action": "connect",
                "host": stack.firewall_ip,
                "port": 8787,
                "timeout": 1.5,
            },
        )
        assert blocked.stdout.strip().startswith("BLOCKED"), blocked.stdout
    finally:
        _docker("rm", "-f", intruder, timeout=30)

    # Worker cannot initiate new connections back to the agent listener.
    listener = _docker(
        "exec",
        "-d",
        stack.helper,
        "python3",
        "-c",
        (
            "import socket,time; s=socket.socket();"
            "s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);"
            "s.bind(('0.0.0.0',19001)); s.listen(); time.sleep(300)"
        ),
        check=True,
    )
    assert listener.returncode == 0
    time.sleep(0.3)
    local = _client_args(
        stack,
        stack.helper,
        {"action": "connect", "host": "127.0.0.1", "port": 19001, "timeout": 1},
    )
    assert local.stdout.strip() == "CONNECTED"
    agent_output = _run_ok(
        stack,
        f"""
python3 - <<'PY'
import socket
try:
    socket.create_connection(({stack.agent_ip!r}, 19001), timeout=2)
    print('CONNECTED')
except OSError as exc:
    print('BLOCKED', type(exc).__name__)
PY
""",
    )
    assert "BLOCKED" in agent_output
    assert "CONNECTED" not in agent_output

    # Egress peer cannot be reached by the worker, and cannot open unsolicited
    # inbound connections to the worker/control port.
    peer = f"{stack.prefix}-peer"
    try:
        _docker(
            "run",
            "-d",
            "--rm",
            "--name",
            peer,
            "--network",
            stack.egress_network,
            stack.worker_image,
            "python3",
            "-c",
            (
                "import socket,time; s=socket.socket();"
                "s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);"
                "s.bind(('0.0.0.0',18080)); s.listen(); time.sleep(300)"
            ),
            check=True,
            timeout=30,
        )
        peer_inspect = json.loads(_docker("inspect", peer, check=True).stdout)[0]
        peer_ip = peer_inspect["NetworkSettings"]["Networks"][
            stack.egress_network
        ]["IPAddress"]
        assert peer_ip
        peer_output = _run_ok(
            stack,
            f"""
python3 - <<'PY'
import socket
try:
    socket.create_connection(({peer_ip!r}, 18080), timeout=2)
    print('CONNECTED')
except OSError as exc:
    print('BLOCKED', type(exc).__name__)
PY
""",
        )
        assert "BLOCKED" in peer_output
        assert "CONNECTED" not in peer_output

        fw_egress_ip = firewall_inspect["NetworkSettings"]["Networks"][
            stack.egress_network
        ]["IPAddress"]
        inbound = _client_args(
            stack,
            peer,
            {
                "action": "connect",
                "host": fw_egress_ip,
                "port": 8787,
                "timeout": 1.5,
            },
        )
        assert inbound.stdout.strip().startswith("BLOCKED"), inbound.stdout

        metadata_output = _run_ok(
            stack,
            """
python3 - <<'PY'
import socket
try:
    socket.create_connection(('169.254.169.254', 80), timeout=2)
    print('CONNECTED')
except OSError as exc:
    print('BLOCKED', type(exc).__name__)
PY
""",
        )
        assert "BLOCKED" in metadata_output
        assert "CONNECTED" not in metadata_output

        gateway_result = _docker(
            "exec",
            stack.firewall_name,
            "ip",
            "-4",
            "route",
            "show",
            "default",
            check=True,
        ).stdout
        tokens = gateway_result.split()
        assert "via" in tokens
        gateway_ip = tokens[tokens.index("via") + 1]
        host_listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        host_listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        host_listener.bind(("0.0.0.0", 0))
        host_listener.listen(5)
        host_port = host_listener.getsockname()[1]
        try:
            host_output = _run_ok(
                stack,
                f"""
python3 - <<'PY'
import socket
try:
    socket.create_connection(({gateway_ip!r}, {host_port}), timeout=2)
    print('CONNECTED')
except OSError as exc:
    print('BLOCKED', type(exc).__name__)
PY
""",
            )
            assert "BLOCKED" in host_output
            assert "CONNECTED" not in host_output
        finally:
            host_listener.close()

        v6_output = _run_ok(
            stack,
            """
python3 - <<'PY'
import socket
try:
    socket.create_connection(('2001:db8::1', 80), timeout=1)
    print('CONNECTED')
except OSError as exc:
    print('BLOCKED', type(exc).__name__)
PY
""",
        )
        assert "CONNECTED" not in v6_output
    finally:
        _docker("rm", "-f", peer, timeout=30)


def test_e2e_public_ipv4_egress_works(stack: E2EStack):
    if not NETWORK_ENABLED:
        pytest.skip("set WORKER_TEST_DOCKER_NETWORK=1 to run public egress check")
    output = _run_ok(
        stack,
        """
python3 - <<'PY'
import socket, urllib.request
print('DNS', socket.gethostbyname('example.com'))
sock = socket.create_connection(('1.1.1.1', 443), timeout=10)
sock.close()
print('TCP_OK')
print('HTTP', urllib.request.urlopen('http://example.com', timeout=10).status)
PY
""",
        http_timeout=90,
    )
    assert "DNS " in output
    assert "TCP_OK\n" in output
    assert "HTTP 200" in output


def test_e2e_detached_child_cleanup_and_fencing_restart_recovery(stack: E2EStack):
    # Normal shell exit: detached background writer is killed and verified.
    normal_ticks = stack.artifacts_dir / f"e2e-normal-ticks-{uuid.uuid4().hex[:6]}.log"
    normal_output = _run_ok(
        stack,
        f"""
( setsid bash -c 'while :; do echo tick >> /workspace/artifacts/{normal_ticks.name}; sleep 0.05; done' >/dev/null 2>&1 < /dev/null & )
sleep 0.2
echo normal-done
""",
    )
    assert "normal-done\n" in normal_output
    assert normal_ticks.exists()
    _assert_stable(normal_ticks)

    # Timeout: detached writer is killed before the timeout terminal event.
    timeout_ticks = stack.artifacts_dir / f"e2e-timeout-ticks-{uuid.uuid4().hex[:6]}.log"
    status, events, body = _exec_events(
        stack,
        f"""
( setsid bash -c 'while :; do echo tick >> /workspace/artifacts/{timeout_ticks.name}; sleep 0.05; done' >/dev/null 2>&1 < /dev/null & )
sleep 30
""",
        request_timeout=0.8,
    )
    assert status == 200, body
    assert events[0] == {"type": "started"}
    terminals = _terminal(events)
    assert len(terminals) == 1
    assert terminals[0]["type"] == "error"
    assert terminals[0]["code"] == "timeout"
    assert timeout_ticks.exists()
    _assert_stable(timeout_ticks)

    # Observed client disconnect: detached writer stops after the request
    # stream is closed by the client.
    disconnect_ticks = stack.artifacts_dir / f"e2e-disconnect-ticks-{uuid.uuid4().hex[:6]}.log"
    disconnected = _client_args(
        stack,
        stack.helper,
        {
            "action": "disconnect",
            "host": stack.firewall_ip,
            "port": 8787,
            "token": WORKER_TOKEN,
            "payload": {
                "command": (
                    f"( setsid bash -c 'while :; do echo tick >> /workspace/artifacts/{disconnect_ticks.name}; "
                    "sleep 0.05; done' >/dev/null 2>&1 < /dev/null & ); "
                    "sleep 0.2; echo spawned; sleep 30"
                )
            },
            "marker": "spawned",
            "timeout": 10,
        },
        timeout=20,
    )
    assert "STATUS 200" in disconnected.stdout
    assert "CLOSED" in disconnected.stdout
    _assert_stable(disconnect_ticks, seconds=2.0)
    assert _run_ok(stack, "echo still-healthy").strip() == "still-healthy"

    # Rule loss fences the worker, kills the active detached tree, and both
    # firewall and worker restart automatically into a verified fresh state.
    initial_fw_restart = int(
        _docker(
            "inspect",
            "-f",
            "{{.RestartCount}}",
            stack.firewall_name,
            check=True,
        ).stdout.strip()
    )
    initial_worker_restart = int(
        _docker(
            "inspect",
            "-f",
            "{{.RestartCount}}",
            stack.worker_name,
            check=True,
        ).stdout.strip()
    )
    tick_name = f"e2e-fence-ticks-{uuid.uuid4().hex[:8]}.log"
    tick_path = stack.artifacts_dir / tick_name
    command = (
        f"( setsid bash -c 'while :; do echo tick >> /workspace/artifacts/{tick_name}; "
        "sleep 0.05; done' >/dev/null 2>&1 < /dev/null & ); sleep 30"
    )
    payload = json.dumps(
        {
            "action": "exec",
            "host": stack.firewall_ip,
            "port": 8787,
            "token": WORKER_TOKEN,
            "payload": {"command": command},
            "timeout": 15,
        }
    )
    stream_process = subprocess.Popen(
        [
            "docker",
            "exec",
            "-i",
            stack.helper,
            "python3",
            "-",
            payload,
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert stream_process.stdin is not None
        stream_process.stdin.write(CLIENT_SCRIPT)
        stream_process.stdin.close()
        assert stream_process.stdout is not None
        first = stream_process.stdout.readline()
        assert first.startswith("STATUS 200"), first
        started_seen = False
        for _ in range(20):
            line = stream_process.stdout.readline()
            if line.strip() == '{"type":"started"}':
                started_seen = True
                break
        assert started_seen
        _wait_until(
            lambda: tick_path.exists() and tick_path.stat().st_size > 0,
            timeout=10,
            message="active detached command tick",
        )
        size_before = tick_path.stat().st_size
        time.sleep(0.4)
        assert tick_path.stat().st_size > size_before

        flushed = _docker(
            "exec", stack.firewall_name, "iptables", "-F", timeout=10
        )
        assert flushed.returncode == 0

        last_size = tick_path.stat().st_size
        stable_since = time.monotonic()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            time.sleep(0.1)
            current = tick_path.stat().st_size if tick_path.exists() else 0
            if current != last_size:
                last_size = current
                stable_since = time.monotonic()
            elif time.monotonic() - stable_since >= 1.2:
                break
        assert time.monotonic() - stable_since >= 1.2, (
            "detached command kept running after firewall lease loss"
        )
        if stream_process.poll() is None:
            stream_process.kill()
            stream_process.wait(timeout=5)
        stream_events: list[dict] = []
        remainder = stream_process.stdout.read()
        for line in remainder.splitlines():
            if line.strip():
                stream_events.append(json.loads(line))
        terminals = _terminal(stream_events)
        assert not terminals or terminals[0]["code"] in {
            "cleanup_failed",
            "shutdown",
        }
        stopped_size = tick_path.stat().st_size
        time.sleep(0.5)
        assert tick_path.stat().st_size == stopped_size
    finally:
        if stream_process.poll() is None:
            stream_process.kill()
            stream_process.wait(timeout=5)

    _wait_until(
        lambda: int(
            _docker(
                "inspect",
                "-f",
                "{{.RestartCount}}",
                stack.firewall_name,
                timeout=5,
            ).stdout.strip()
            or "0"
        )
        > initial_fw_restart,
        timeout=20,
        message="firewall restart after rule loss",
    )
    _wait_until(
        lambda: _docker(
            "inspect",
            "-f",
            "{{.State.Health.Status}}",
            stack.firewall_name,
            timeout=5,
        ).stdout.strip()
        == "healthy",
        timeout=30,
        message="recovered firewall health",
    )
    _wait_until(
        lambda: int(
            _docker(
                "inspect",
                "-f",
                "{{.RestartCount}}",
                stack.worker_name,
                timeout=5,
            ).stdout.strip()
            or "0"
        )
        > initial_worker_restart,
        timeout=30,
        message="worker restart after lease loss",
    )
    _wait_until(
        lambda: _worker_healthy(stack),
        timeout=45,
        message="recovered worker health",
    )
    fw_inspect = json.loads(
        _docker("inspect", stack.firewall_name, check=True).stdout
    )[0]
    worker_inspect = json.loads(
        _docker("inspect", stack.worker_name, check=True).stdout
    )[0]
    assert worker_inspect["State"]["StartedAt"] >= fw_inspect["State"]["StartedAt"]
    rules = _docker("exec", stack.firewall_name, "iptables", "-S", check=True).stdout
    assert "-P INPUT DROP" in rules
    assert "-P OUTPUT DROP" in rules
    assert "-A WORKER-OUTPUT -d 10.0.0.0/8" in rules
    healthcheck = _docker(
        "exec",
        stack.firewall_name,
        "python",
        "-I",
        "/opt/firewall/entrypoint.py",
        "healthcheck",
        timeout=10,
    )
    assert healthcheck.returncode == 0, healthcheck.stderr
    assert _run_ok(stack, "echo recovered-command").strip() == "recovered-command"


def test_e2e_dev_separation_rendered_where_feasible(stack: E2EStack):
    # Static rendered separation check; the full runtime dev-stack check lives
    # in tests/test_worker_dev_docker.py.
    prod_config = _compose(
        stack,
        "config",
        "--format",
        "json",
        timeout=30,
        include_override=False,
    )
    assert prod_config.returncode == 0, prod_config.stderr
    prod = json.loads(prod_config.stdout)
    assert {
        "worker",
        "worker-firewall",
    } <= set(prod["services"])
    assert "worker-dev" not in prod["services"]
    assert "worker-firewall-dev" not in prod["services"]
    assert prod["services"]["worker"]["network_mode"] == "service:worker-firewall"
    assert not prod["services"]["worker"].get("ports")
    worker_mounts = _service_volumes(prod["services"]["worker"])
    assert worker_mounts["/workspace/skills"] is True
    assert worker_mounts["/workspace/bin"] is True
    assert worker_mounts["/workspace/artifacts"] is False
    assert _service_networks(prod["services"]["web"]) == {"agent-net"}
    assert _service_networks(prod["services"]["voice-gateway"]) == {
        "agent-net"
    }
    assert "worker-control" in _service_networks(prod["services"]["agent"])
    assert "worker-egress" not in _service_networks(prod["services"]["agent"])

    dev_env = dict(stack.env)
    dev_env.update(
        {
            "WORKER_DEV_AUTH_TOKEN": DEV_WORKER_TOKEN,
            "WORKER_DEV_CREDENTIALS": json.dumps(
                {"DEV_E2E_CREDENTIAL": DEV_CREDENTIAL_SECRET}
            ),
            "WORKER_DEV_PORT": str(DEV_PORT),
        }
    )
    dev_config = _compose_raw(
        stack.project_dir,
        stack.project,
        [
            stack.project_dir / "docker-compose.yml",
            stack.project_dir / "compose.dev.yaml",
        ],
        ["config", "--format", "json"],
        env=dev_env,
        timeout=30,
    )
    assert dev_config.returncode == 0, dev_config.stderr
    dev = json.loads(dev_config.stdout)
    assert {"worker-dev", "worker-firewall-dev"} <= set(dev["services"])
    assert "worker" in dev["services"]
    assert "worker-firewall" in dev["services"]
    assert dev["services"]["worker-dev"]["container_name"] == "worker-dev"
    assert (
        dev["services"]["worker-firewall-dev"]["container_name"]
        == "worker-firewall-dev"
    )
    assert dev["services"]["worker-dev"]["image"] == "skill-worker-dev:local"
    assert (
        dev["services"]["worker-firewall-dev"]["image"]
        == "skill-worker-firewall-dev:local"
    )
    dev_ports = dev["services"]["worker-firewall-dev"]["ports"]
    assert len(dev_ports) == 1
    port_entry = dev_ports[0]
    if isinstance(port_entry, dict):
        assert port_entry["host_ip"] == "127.0.0.1"
        assert int(port_entry["published"]) == DEV_PORT
        assert int(port_entry["target"]) == 8787
        assert port_entry["protocol"] == "tcp"
    else:
        assert port_entry == f"127.0.0.1:{DEV_PORT}:8787"
    assert "worker_dev_workspace" in dev["volumes"]
    assert "worker_dev_home" in dev["volumes"]
    assert "worker_dev_firewall_lease" in dev["volumes"]
    assert "worker-dev-control" in dev["networks"]
    assert dev["networks"]["worker-dev-control"].get("internal") is True
    dev_worker_env = dev["services"]["worker-dev"]["environment"]
    assert dev_worker_env["WORKER_AUTH_TOKEN"] == DEV_WORKER_TOKEN
    assert (
        dev_worker_env["WORKER_CREDENTIALS"]
        == json.dumps({"DEV_E2E_CREDENTIAL": DEV_CREDENTIAL_SECRET})
    )
    for forbidden in (PWA_SECRET, WORKER_TOKEN, AGENT_KEY_SECRET):
        assert forbidden not in json.dumps(dev_worker_env)
    dev_fw_env = dev["services"]["worker-firewall-dev"]["environment"]
    for forbidden in (
        PWA_SECRET,
        WORKER_TOKEN,
        DEV_WORKER_TOKEN,
        AGENT_KEY_SECRET,
        WORKER_CREDENTIAL_SECRET,
        DEV_CREDENTIAL_SECRET,
    ):
        assert forbidden not in json.dumps(dev_fw_env)
    missing_env = dict(stack.env)
    missing_dev = _compose_raw(
        stack.project_dir,
        stack.project,
        [
            stack.project_dir / "docker-compose.yml",
            stack.project_dir / "compose.dev.yaml",
        ],
        ["config", "--quiet"],
        env=missing_env,
        timeout=30,
    )
    assert missing_dev.returncode != 0
    assert "WORKER_DEV_AUTH_TOKEN" in missing_dev.stderr
    for secret in (PWA_SECRET, WORKER_TOKEN, AGENT_KEY_SECRET):
        assert secret not in missing_dev.stderr
