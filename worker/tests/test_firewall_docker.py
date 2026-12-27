from __future__ import annotations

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

PWA_SECRET = "firewall-docker-pwa-secret-1122"
WORKER_TOKEN = "firewall-docker-worker-token-3344"
AGENT_SECRET = "firewall-docker-agent-key-5566"
WORKER_CREDENTIAL_SECRET = "firewall-docker-worker-credential-7788"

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
            f"docker command failed ({result.returncode}): {args[:3]}"
        )
    return result


def _compose(
    stack: "FirewallStack", *args: str, env: dict[str, str] | None = None,
    timeout: int = 300,
) -> subprocess.CompletedProcess[str]:
    command = [
        "docker",
        "compose",
        "-p",
        stack.project,
        "-f",
        str(stack.project_dir / "docker-compose.yml"),
    ]
    if stack.override_file is not None and "--static" not in args:
        command += ["-f", str(stack.override_file)]
    command += [arg for arg in args if arg != "--static"]
    return subprocess.run(
        command,
        cwd=str(stack.project_dir),
        env=stack.env if env is None else env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _client_args(
    stack: "FirewallStack",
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


def _parse_events(script_result: subprocess.CompletedProcess[str]) -> tuple[int, list[dict]]:
    lines = script_result.stdout.splitlines()
    assert lines, f"no client output; stderr={script_result.stderr!r}"
    assert lines[0].startswith("STATUS "), lines[0]
    status = int(lines[0].split(" ", 1)[1])
    events: list[dict] = []
    if status == 200:
        for line in lines[1:]:
            if line.strip():
                events.append(json.loads(line))
    return status, events


def _exec_events(
    stack: "FirewallStack",
    helper: str,
    command: str,
    *,
    token: str | None = WORKER_TOKEN,
    timeout: int = 40,
) -> tuple[int, list[dict], str]:
    result = _client_args(
        stack,
        helper,
        {
            "action": "exec",
            "host": stack.firewall_ip,
            "port": 8787,
            "token": token,
            "payload": {"command": command},
            "timeout": timeout,
        },
        timeout=timeout + 10,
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


def _wait_until(predicate, timeout: float, message: str):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(0.1)
    raise AssertionError(f"timed out waiting for {message}; last={last!r}")


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("0.0.0.0", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _pick_control_subnet() -> str:
    import ipaddress

    used = []
    listed = _docker("network", "ls", "-q").stdout.split()
    for network_id in listed:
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
    for third in range(200, 250):
        candidate = ipaddress.ip_network(f"172.29.{third}.0/24")
        if not any(candidate.overlaps(network) for network in used):
            return str(candidate)
    raise AssertionError("could not find an unused subnet for firewall test")


@dataclass
class FirewallStack:
    project_dir: Path
    project: str
    prefix: str
    env: dict[str, str]
    subnet: str
    agent_ip: str
    firewall_ip: str
    helper: str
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


def _copy_build_inputs(project_dir: Path) -> None:
    shutil.copy2(REPO_ROOT / "docker-compose.yml", project_dir / "docker-compose.yml")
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
    for root, dirs, files in os.walk(artifacts):
        os.chmod(root, 0o777)
        for filename in files:
            os.chmod(Path(root) / filename, 0o666)


@pytest.fixture(scope="module")
def stack(tmp_path_factory):
    if not DOCKER_ENABLED:
        pytest.skip("set WORKER_TEST_DOCKER=1 to run firewall container tests")
    if shutil.which("docker") is None:
        pytest.skip("docker CLI is unavailable")
    check = _docker("info", "--format", "{{.ServerVersion}}", timeout=15)
    if check.returncode != 0:
        pytest.skip("docker daemon is unavailable")
    base = Path(
        os.environ.get(
            "WORKER_TEST_DOCKER_DIR",
            str(tmp_path_factory.mktemp("firewall-docker")),
        )
    )
    base.mkdir(parents=True, exist_ok=True)
    suffix = uuid.uuid4().hex[:8]
    project_dir = base / f"firewall-{os.getpid()}-{suffix}"
    project_dir.mkdir()
    _copy_build_inputs(project_dir)
    project = f"fwtest{suffix}"
    prefix = f"fwtest{suffix}"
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
            "OPENAI_API_KEY": AGENT_SECRET,
            "WORKER_CREDENTIALS": json.dumps(
                {"TEST_WORKER_CREDENTIAL": WORKER_CREDENTIAL_SECRET}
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
    stack = FirewallStack(
        project_dir=project_dir,
        project=project,
        prefix=prefix,
        env=env,
        subnet=subnet,
        agent_ip=agent_ip,
        firewall_ip=firewall_ip,
        helper=f"{prefix}-agent-helper",
    )
    helper_started = False
    try:
        built = _compose(stack, "build", "worker-firewall", "worker", timeout=900)
        assert built.returncode == 0, "failed to build worker/firewall images"
        probe = _docker(
            "run",
            "--rm",
            "--network",
            "none",
            "--security-opt",
            "no-new-privileges:true",
            "skill-worker-firewall:local",
            "python",
            "-c",
            "pass",
            timeout=30,
        )
        if probe.returncode != 0:
            override = project_dir / "compose.test-override.yaml"
            override.write_text(
                "services:\n"
                "  worker-firewall:\n"
                "    security_opt: !reset []\n"
                "  worker:\n"
                "    security_opt: !reset []\n"
            )
            stack.override_file = override
        up = _compose(stack, "up", "-d", "worker-firewall", "worker", timeout=180)
        assert up.returncode == 0, "failed to start worker/firewall from root compose"
        agent_result = _docker(
            "run",
            "-d",
            "--rm",
            "--name",
            stack.helper,
            "--network",
            stack.control_network,
            "--ip",
            agent_ip,
            "skill-worker:local",
            "python3",
            "-c",
            "import time; time.sleep(3600)",
            timeout=30,
        )
        assert agent_result.returncode == 0, "failed to start agent test helper"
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
            message="firewall health",
        )
        _wait_until(
            lambda: _client_args(
                stack,
                stack.helper,
                {
                    "action": "get",
                    "host": firewall_ip,
                    "port": 8787,
                    "path": "/healthz",
                    "timeout": 2,
                },
                timeout=5,
            ).stdout.startswith("STATUS 200"),
            timeout=40,
            message="worker health via agent control path",
        )
        yield stack
    finally:
        if helper_started:
            _docker("rm", "-f", stack.helper, timeout=30)
        _compose(stack, "down", "-v", "--remove-orphans", timeout=120)
        shutil.rmtree(project_dir, ignore_errors=True)


def _service_networks(service: dict) -> set[str]:
    networks = service.get("networks")
    if isinstance(networks, dict):
        return set(networks)
    if isinstance(networks, list):
        return set(networks)
    return set()


def _service_volumes(service: dict) -> list[tuple[str, str, bool]]:
    entries: list[tuple[str, str, bool]] = []
    for item in service.get("volumes") or []:
        if isinstance(item, dict):
            read_only = item.get("read_only") is True
            entries.append(
                (
                    str(item.get("source", "")),
                    str(item.get("target", "")),
                    read_only,
                )
            )
        else:
            parts = str(item).split(":")
            source = parts[0] if parts else ""
            target = parts[1] if len(parts) > 1 else ""
            read_only = len(parts) > 2 and "ro" in parts[2].split(",")
            entries.append((source, target, read_only))
    return entries


def test_root_compose_starts_isolated_worker_and_firewall_with_lease(stack):
    config_result = _compose(stack, "config", "--format", "json", "--static")
    assert config_result.returncode == 0, "compose config failed"
    config = json.loads(config_result.stdout)
    services = config["services"]

    # Agent has the authenticated control path but no dependency on the worker.
    agent = services["agent"]
    assert {"agent-net", "worker-control"} <= _service_networks(agent)
    assert "worker-egress" not in _service_networks(agent)
    assert agent["networks"]["worker-control"]["ipv4_address"] == stack.agent_ip
    agent_env = agent["environment"]
    assert agent_env.get("WORKER_URL") == "http://worker:8787"
    assert agent_env.get("WORKER_AUTH_TOKEN") == WORKER_TOKEN
    assert "worker" not in (agent.get("depends_on") or {})
    assert all(
        "docker.sock" not in source
        for source, _target, _ro in _service_volumes(agent)
    )
    for name in ("web", "voice-gateway"):
        networks = _service_networks(services[name])
        assert networks == {"agent-net"}, name

    worker = services["worker"]
    assert worker.get("network_mode") == "service:worker-firewall"
    assert not worker.get("ports")
    assert worker["depends_on"]["worker-firewall"]["condition"] == "service_healthy"
    assert "ALL" in worker["cap_drop"]
    assert {
        cap.removeprefix("CAP_") for cap in worker["cap_add"]
    } == {"SETUID", "SETGID"}
    assert worker.get("read_only") is True
    assert any(
        "no-new-privileges" in str(option)
        for option in (worker.get("security_opt") or [])
    )
    worker_mounts = _service_volumes(worker)
    assert all("docker.sock" not in source for source, _t, _ro in worker_mounts)
    worker_mount_map = {target: (source, ro) for source, target, ro in worker_mounts}
    assert worker_mount_map["/workspace/skills"][1] is True
    assert worker_mount_map["/workspace/bin"][1] is True
    assert worker_mount_map["/workspace/artifacts"][1] is False
    assert worker_mount_map["/run/worker-firewall"][1] is True
    assert not any(
        marker in target
        for marker in ("/data", "/extensions", "soul.md", "docker.sock")
        for target in worker_mount_map
    )

    firewall = services["worker-firewall"]
    assert set(firewall["cap_add"]) == {"NET_ADMIN"}
    assert "ALL" in firewall["cap_drop"]
    assert firewall.get("read_only") is True
    assert not firewall.get("ports")
    assert _service_networks(firewall) == {"worker-control", "worker-egress"}
    assert any(
        "no-new-privileges" in str(option)
        for option in (firewall.get("security_opt") or [])
    )
    firewall_mounts = _service_volumes(firewall)
    assert all("docker.sock" not in source for source, _t, _ro in firewall_mounts)
    firewall_mount_map = {target: (source, ro) for source, target, ro in firewall_mounts}
    assert firewall_mount_map["/run/worker-firewall"][1] is False

    networks = config["networks"]
    assert networks["worker-control"].get("internal") is True
    assert not networks["worker-egress"].get("internal")
    volumes = config["volumes"]
    for volume in ("worker_workspace", "worker_home", "worker_firewall_lease"):
        assert volume in volumes

    # Missing worker token fails closed before starting any container.
    missing_env = dict(stack.env)
    missing_env.pop("WORKER_AUTH_TOKEN", None)
    missing = _compose(
        stack, "config", "--quiet", "--static", env=missing_env, timeout=30
    )
    assert missing.returncode != 0
    assert "WORKER_AUTH_TOKEN" in missing.stderr
    assert PWA_SECRET not in missing.stderr
    assert WORKER_TOKEN not in missing.stderr

    # Runtime container hardening/mount/network checks.
    fw_inspect = json.loads(
        _docker("inspect", stack.firewall_name, check=True).stdout
    )[0]
    fw_host = fw_inspect["HostConfig"]
    assert fw_host["ReadonlyRootfs"] is True
    assert "ALL" in fw_host["CapDrop"]
    assert {cap.removeprefix("CAP_") for cap in fw_host["CapAdd"]} == {"NET_ADMIN"}
    assert not fw_host.get("PortBindings")
    assert all(
        "docker.sock" not in (bind or "")
        for bind in (fw_host.get("Binds") or [])
    )
    assert set(fw_inspect["NetworkSettings"]["Networks"]) == {
        stack.control_network,
        stack.egress_network,
    }
    assert not any(
        name.endswith("agent-net")
        for name in fw_inspect["NetworkSettings"]["Networks"]
    )
    fw_mounts = {
        mount["Destination"]: mount for mount in fw_inspect["Mounts"]
    }
    assert fw_mounts["/run/worker-firewall"]["RW"] is True
    assert all(
        "docker.sock" not in mount["Source"] for mount in fw_inspect["Mounts"]
    )
    no_new_privs = _docker(
        "exec",
        stack.firewall_name,
        "awk",
        "/^NoNewPrivs:/ {print $2}",
        "/proc/1/status",
        check=True,
    ).stdout.strip()
    assert no_new_privs == "1"

    worker_inspect = json.loads(
        _docker("inspect", stack.worker_name, check=True).stdout
    )[0]
    worker_host = worker_inspect["HostConfig"]
    assert worker_host["ReadonlyRootfs"] is True
    assert worker_host["NetworkMode"].startswith("container:")
    assert not worker_host.get("PortBindings")
    assert "ALL" in worker_host["CapDrop"]
    assert {
        cap.removeprefix("CAP_") for cap in worker_host["CapAdd"]
    } == {"SETUID", "SETGID"}
    assert worker_host.get("Memory", 0) > 0
    assert worker_host.get("NanoCpus", 0) > 0
    assert worker_host.get("PidsLimit", 0) > 0
    worker_mounts = {
        mount["Destination"]: mount for mount in worker_inspect["Mounts"]
    }
    assert worker_mounts["/workspace/artifacts"]["RW"] is True
    assert worker_mounts["/workspace/skills"]["RW"] is False
    assert worker_mounts["/workspace/bin"]["RW"] is False
    assert worker_mounts["/home/worker"]["RW"] is True
    assert worker_mounts["/run/worker-firewall"]["RW"] is False
    assert "/data" not in worker_mounts
    assert all(
        "docker.sock" not in mount["Source"]
        for mount in worker_inspect["Mounts"]
    )

    command = (
        "printf 'uid=%s\\n' \"$(id -u)\"; "
        "printf 'cap-eff=%s\\n' \"$(awk '/^CapEff:/{print $2}' /proc/self/status)\"; "
        "printf 'no-new-privs=%s\\n' \"$(awk '/^NoNewPrivs:/{print $2}' /proc/self/status)\"; "
        "printf 'resolv='; grep '^nameserver' /etc/resolv.conf | tr '\\n' ','; echo; "
        "printf 'nns=%s\\n' \"$(grep -c '^nameserver' /etc/resolv.conf)\"; "
        "printf 'resolv-has-internal=%s\\n' \"$(grep -c '127.0.0.11' /etc/resolv.conf || true)\"; "
        "printf 'pwa=%s\\n' \"${PWA_AUTH_TOKEN:-absent}\"; "
        "printf 'agent=%s\\n' \"${OPENAI_API_KEY:-absent}\"; "
        "printf 'token=%s\\n' \"${WORKER_AUTH_TOKEN:-absent}\"; "
        "printf 'cred=%s\\n' \"${TEST_WORKER_CREDENTIAL:+present}\"; "
        "if touch /etc/should-fail 2>/dev/null; then echo ROOTFS_WRITABLE; else echo ROOTFS_READONLY; fi; "
        "printf deliverable > /workspace/artifacts/<name>; echo ARTIFACT_WRITTEN; "
        "if touch /workspace/skills/evil 2>/dev/null; then echo SKILL_WRITABLE; else echo SKILL_READONLY; fi; "
        "if touch /workspace/bin/evil 2>/dev/null; then echo BIN_WRITABLE; else echo BIN_READONLY; fi; "
        "if [ -e /data ] || [ -e /workspace/soul.md ] || [ -e /workspace/extensions ]; then echo AGENT_DATA_LEAK; fi"
    )
    marker_name = f"docker-check-{uuid.uuid4().hex[:8]}.txt"
    command = command.replace("<name>", marker_name)
    status, events, _ = _exec_events(stack, stack.helper, command)
    assert status == 200
    output = _output_text(events)
    assert "uid=1000\n" in output
    assert "cap-eff=0000000000000000\n" in output
    assert "no-new-privs=1\n" in output
    assert "resolv=nameserver 1.1.1.1,nameserver 8.8.8.8,\n" in output
    assert "resolv-has-internal=0\n" in output
    assert "pwa=absent\n" in output
    assert "agent=absent\n" in output
    assert "token=absent\n" in output
    assert "cred=present\n" in output
    assert "ROOTFS_READONLY\n" in output
    assert "ARTIFACT_WRITTEN\n" in output
    assert "SKILL_READONLY\n" in output
    assert "BIN_READONLY\n" in output
    assert "ROOTFS_WRITABLE" not in output
    assert "SKILL_WRITABLE" not in output
    assert "BIN_WRITABLE" not in output
    assert "AGENT_DATA_LEAK" not in output
    for secret in (PWA_SECRET, WORKER_TOKEN, AGENT_SECRET, WORKER_CREDENTIAL_SECRET):
        assert secret not in output
    assert (stack.artifacts_dir / marker_name).read_text() == "deliverable"

    # Only the configured agent IP can open a new control connection.
    resolved = _client_args(
        stack,
        stack.helper,
        {"action": "resolve", "name": "worker"},
    )
    assert resolved.stdout.strip() == f"ADDR {stack.firewall_ip}"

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
            "skill-worker:local",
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

    # Worker cannot initiate new connections back to the agent listener on the
    # control network.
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
    connect_cmd = (
        "python3 - <<'PY'\n"
        "import socket\n"
        "try:\n"
        f"    socket.create_connection(({stack.agent_ip!r}, 19001), timeout=2)\n"
        "    print('CONNECTED')\n"
        "except OSError as exc:\n"
        "    print('BLOCKED', type(exc).__name__)\n"
        "PY"
    )
    status, events, _ = _exec_events(stack, stack.helper, connect_cmd)
    assert status == 200
    agent_blocked_output = _output_text(events)
    assert "BLOCKED" in agent_blocked_output
    assert "CONNECTED" not in agent_blocked_output

    # Egress-network peer: worker cannot reach private/LAN peers, and a peer
    # cannot open unsolicited inbound connections to the worker/control port.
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
            "skill-worker:local",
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
        peer_cmd = (
            "python3 - <<'PY'\n"
            "import socket\n"
            "try:\n"
            f"    socket.create_connection(({peer_ip!r}, 18080), timeout=2)\n"
            "    print('CONNECTED')\n"
            "except OSError as exc:\n"
            "    print('BLOCKED', type(exc).__name__)\n"
            "PY"
        )
        status, events, _ = _exec_events(stack, stack.helper, peer_cmd)
        assert status == 200
        peer_output = _output_text(events)
        assert "BLOCKED" in peer_output
        assert "CONNECTED" not in peer_output

        fw_egress_ip = fw_inspect["NetworkSettings"]["Networks"][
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

        metadata_cmd = (
            "python3 - <<'PY'\n"
            "import socket\n"
            "try:\n"
            "    socket.create_connection(('169.254.169.254', 80), timeout=2)\n"
            "    print('CONNECTED')\n"
            "except OSError as exc:\n"
            "    print('BLOCKED', type(exc).__name__)\n"
            "PY"
        )
        status, events, _ = _exec_events(stack, stack.helper, metadata_cmd)
        assert status == 200
        metadata_output = _output_text(events)
        assert "BLOCKED" in metadata_output
        assert "CONNECTED" not in metadata_output

        # Host gateway/LAN-style destination with a live host listener.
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
            host_cmd = (
                "python3 - <<'PY'\n"
                "import socket\n"
                "try:\n"
                f"    socket.create_connection(({gateway_ip!r}, {host_port}), timeout=2)\n"
                "    print('CONNECTED')\n"
                "except OSError as exc:\n"
                "    print('BLOCKED', type(exc).__name__)\n"
                "PY"
            )
            status, events, _ = _exec_events(stack, stack.helper, host_cmd)
            assert status == 200
            host_output = _output_text(events)
            assert "BLOCKED" in host_output
            assert "CONNECTED" not in host_output
        finally:
            host_listener.close()

        # Non-loopback IPv6 is dropped by the actual kernel ruleset.
        ipv6_rules = _docker(
            "exec",
            stack.firewall_name,
            "ip6tables",
            "-S",
            check=True,
        ).stdout
        assert "-P INPUT DROP" in ipv6_rules
        assert "-P OUTPUT DROP" in ipv6_rules
        assert "-P FORWARD DROP" in ipv6_rules
        assert "-A INPUT -i lo -j ACCEPT" in ipv6_rules
        assert "-A OUTPUT -o lo -j ACCEPT" in ipv6_rules
        v6_cmd = (
            "python3 - <<'PY'\n"
            "import socket\n"
            "try:\n"
            "    socket.create_connection(('2001:db8::1', 80), timeout=1)\n"
            "    print('CONNECTED')\n"
            "except OSError as exc:\n"
            "    print('BLOCKED', type(exc).__name__)\n"
            "PY"
        )
        status, events, _ = _exec_events(stack, stack.helper, v6_cmd)
        assert status == 200
        assert "CONNECTED" not in _output_text(events)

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
    finally:
        _docker("rm", "-f", peer, timeout=30)


def test_public_ipv4_egress_works(stack):
    if not NETWORK_ENABLED:
        pytest.skip(
            "set WORKER_TEST_DOCKER_NETWORK=1 to run public egress check"
        )
    command = (
        "python3 - <<'PY'\n"
        "import socket, urllib.request\n"
        "print('DNS', socket.gethostbyname('example.com'))\n"
        "sock = socket.create_connection(('1.1.1.1', 443), timeout=10)\n"
        "sock.close()\n"
        "print('TCP_OK')\n"
        "print('HTTP', urllib.request.urlopen('http://example.com', timeout=10).status)\n"
        "PY"
    )
    status, events, _ = _exec_events(
        stack, stack.helper, command, timeout=60
    )
    assert status == 200
    output = _output_text(events)
    assert "DNS " in output
    assert "TCP_OK\n" in output
    assert "HTTP 200" in output


def test_rule_loss_fences_active_command_and_recovers_after_verification(stack):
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
    tick_name = f"fence-ticks-{uuid.uuid4().hex[:8]}.log"
    tick_path = stack.artifacts_dir / tick_name
    command = (
        f"( setsid bash -c 'while :; do echo tick >> /workspace/artifacts/{tick_name}; "
        "sleep 0.05; done' >/dev/null 2>&1 < /dev/null & ); sleep 30"
    )
    script = CLIENT_SCRIPT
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
    assert stream_process.stdin is not None
    stream_process.stdin.write(script)
    stream_process.stdin.close()
    try:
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
            "exec",
            stack.firewall_name,
            "iptables",
            "-F",
            timeout=10,
        )
        assert flushed.returncode == 0

        # The fence kills the detached tree; the stream may end with a terminal
        # error or disconnect without one (uncertain), depending on whether the
        # firewall/worker network namespace restarts first.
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
        assert tick_path.stat().st_size == stopped_size, (
            "detached command resumed after fencing"
        )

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
            lambda: _client_args(
                stack,
                stack.helper,
                {
                    "action": "get",
                    "host": stack.firewall_ip,
                    "port": 8787,
                    "path": "/healthz",
                    "timeout": 2,
                },
                timeout=5,
            ).stdout.startswith("STATUS 200"),
            timeout=45,
            message="recovered worker health",
        )
        rules = _docker(
            "exec", stack.firewall_name, "iptables", "-S", check=True
        ).stdout
        assert "-P INPUT DROP" in rules
        assert "-P OUTPUT DROP" in rules
        assert "-A WORKER-OUTPUT -d 10.0.0.0/8" in rules
        assert "-j REJECT --reject-with icmp-port-unreachable" in rules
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

        fw_started_at = _docker(
            "inspect",
            "-f",
            "{{.State.StartedAt}}",
            stack.firewall_name,
            check=True,
        ).stdout.strip()
        worker_started_at = _docker(
            "inspect",
            "-f",
            "{{.State.StartedAt}}",
            stack.worker_name,
            check=True,
        ).stdout.strip()
        assert worker_started_at >= fw_started_at
        status, events, _ = _exec_events(
            stack, stack.helper, "printf 'recovered\\n'"
        )
        assert status == 200
        assert _output_text(events) == "recovered\n"
        assert _terminal(events) == [{"type": "exit", "exit_code": 0}]
    finally:
        if stream_process.poll() is None:
            stream_process.kill()
            stream_process.wait(timeout=5)
