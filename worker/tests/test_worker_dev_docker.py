from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCKER_ENABLED = os.environ.get("WORKER_TEST_DOCKER") == "1"

PWA_SECRET = "dev-docker-pwa-secret-1100"
PROD_WORKER_TOKEN = "dev-docker-prod-worker-token-2200"
DEV_WORKER_TOKEN = "dev-docker-dev-worker-token-3300"
AGENT_SECRET = "dev-docker-agent-key-4400"
PROD_CREDENTIAL_SECRET = "dev-docker-prod-credential-5500"
DEV_CREDENTIAL_SECRET = "dev-docker-dev-credential-6600"

STREAM_CLIENT = r'''
import http.client
import json
import sys

args = json.loads(sys.argv[1])
conn = http.client.HTTPConnection(args["host"], args["port"], timeout=args.get("timeout", 30))
body = json.dumps({"command": args["command"]})
headers = {"Content-Type": "application/json", "Authorization": "Bearer " + args["token"]}
conn.request("POST", "/exec", body=body, headers=headers)
response = conn.getresponse()
print("STATUS " + str(response.status), flush=True)
while True:
    line = response.readline()
    if not line:
        break
    sys.stdout.write(line.decode("utf-8", "replace"))
    sys.stdout.flush()
'''


def _docker(*args: str, timeout: int = 120, check: bool = False):
    result = subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=timeout
    )
    if check and result.returncode != 0:
        raise AssertionError(f"docker command failed ({result.returncode}): {args[:3]}")
    return result


def _compose(
    stack: "DevStack",
    *args: str,
    env: dict[str, str] | None = None,
    timeout: int = 300,
    include_override: bool = True,
):
    command = [
        "docker",
        "compose",
        "-p",
        stack.project,
        "-f",
        str(stack.project_dir / "docker-compose.yml"),
        "-f",
        str(stack.project_dir / "compose.dev.yaml"),
    ]
    if stack.override_file is not None and include_override:
        command += ["-f", str(stack.override_file)]
    command += list(args)
    return subprocess.run(
        command,
        cwd=str(stack.project_dir),
        env=stack.env if env is None else env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _prod_compose(
    stack: "DevStack",
    *args: str,
    env: dict[str, str] | None = None,
    timeout: int = 120,
):
    command = [
        "docker",
        "compose",
        "-p",
        stack.project,
        "-f",
        str(stack.project_dir / "docker-compose.yml"),
        *args,
    ]
    return subprocess.run(
        command,
        cwd=str(stack.project_dir),
        env=stack.env if env is None else env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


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
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _pick_unused_subnets() -> tuple[str, str]:
    import ipaddress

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
    candidates = []
    for second in (228, 227, 226, 225, 224):
        for third in range(2, 250):
            candidate = ipaddress.ip_network(f"172.{second}.{third}.0/24")
            if not any(candidate.overlaps(network) for network in used):
                candidates.append(str(candidate))
                if len(candidates) == 2:
                    return candidates[0], candidates[1]
    raise AssertionError("could not find unused dev subnets")


@dataclass
class DevStack:
    project_dir: Path
    project: str
    prefix: str
    env: dict[str, str]
    port: int
    control_subnet: str
    control_host_ip: str
    control_worker_ip: str
    egress_subnet: str
    egress_gateway_ip: str
    override_file: Path | None = None

    @property
    def firewall_name(self) -> str:
        return f"{self.prefix}-worker-firewall-dev"

    @property
    def worker_name(self) -> str:
        return f"{self.prefix}-worker-dev"

    @property
    def worker_image(self) -> str:
        return f"skill-worker-devtest-{self.prefix}:local"

    @property
    def firewall_image(self) -> str:
        return f"skill-worker-firewall-devtest-{self.prefix}:local"

    @property
    def artifacts_dir(self) -> Path:
        return self.project_dir / "workspace" / "artifacts"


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
    for root, dirs, files in os.walk(artifacts):
        os.chmod(root, 0o777)
        for filename in files:
            os.chmod(Path(root) / filename, 0o666)


@pytest.fixture(scope="module")
def dev_stack(tmp_path_factory):
    if not DOCKER_ENABLED:
        pytest.skip("set WORKER_TEST_DOCKER=1 to run dev worker container tests")
    if shutil.which("docker") is None:
        pytest.skip("docker CLI is unavailable")
    if _docker("info", "--format", "{{.ServerVersion}}", timeout=15).returncode != 0:
        pytest.skip("docker daemon is unavailable")
    base = Path(
        os.environ.get(
            "WORKER_TEST_DOCKER_DIR",
            str(tmp_path_factory.mktemp("worker-dev-docker")),
        )
    )
    base.mkdir(parents=True, exist_ok=True)
    suffix = uuid.uuid4().hex[:8]
    project_dir = base / f"dev-{os.getpid()}-{suffix}"
    project_dir.mkdir()
    _copy_project_inputs(project_dir)
    project = f"devtest{suffix}"
    prefix = f"devtest{suffix}"
    control_subnet, egress_subnet = _pick_unused_subnets()
    control_base = control_subnet.rsplit(".", 1)[0]
    egress_base = egress_subnet.rsplit(".", 1)[0]
    control_host_ip = f"{control_base}.1"
    control_worker_ip = f"{control_base}.10"
    egress_gateway_ip = f"{egress_base}.1"
    port = _free_port()
    env = os.environ.copy()
    env.pop("WORKER_URL", None)
    env.pop("WORKER_AUTH_TOKEN", None)
    env.pop("WORKER_CREDENTIALS", None)
    env.update(
        {
            "AGENT_CONTAINER_PREFIX": prefix,
            "PWA_AUTH_TOKEN": PWA_SECRET,
            "WORKER_AUTH_TOKEN": PROD_WORKER_TOKEN,
            "WORKER_CREDENTIALS": json.dumps(
                {"PROD_WORKER_CREDENTIAL": PROD_CREDENTIAL_SECRET}
            ),
            "OPENAI_API_KEY": AGENT_SECRET,
            "WORKER_DEV_AUTH_TOKEN": DEV_WORKER_TOKEN,
            "WORKER_DEV_CREDENTIALS": json.dumps(
                {"DEV_WORKER_CREDENTIAL": DEV_CREDENTIAL_SECRET}
            ),
            "WORKER_DEV_PORT": str(port),
            "WORKER_DEV_CONTROL_SUBNET": control_subnet,
            "WORKER_DEV_CONTROL_HOST_IP": control_host_ip,
            "WORKER_DEV_CONTROL_WORKER_IP": control_worker_ip,
            "WORKER_DEV_EGRESS_SUBNET": egress_subnet,
            "WORKER_DEV_EGRESS_GATEWAY_IP": egress_gateway_ip,
            "WORKER_FIREWALL_LEASE_MAX_AGE_SECONDS": "4",
            "WORKER_FIREWALL_LEASE_REFRESH_SECONDS": "1",
            "WORKER_FIREWALL_LEASE_CHECK_INTERVAL_SECONDS": "0.2",
            "WORKER_FIREWALL_STARTUP_TIMEOUT_SECONDS": "15",
            "WORKER_TERMINATE_GRACE_SECONDS": "0.3",
            "WORKER_CLEANUP_VERIFY_TIMEOUT_SECONDS": "1.0",
        }
    )
    stack = DevStack(
        project_dir=project_dir,
        project=project,
        prefix=prefix,
        env=env,
        port=port,
        control_subnet=control_subnet,
        control_host_ip=control_host_ip,
        control_worker_ip=control_worker_ip,
        egress_subnet=egress_subnet,
        egress_gateway_ip=egress_gateway_ip,
    )
    override = project_dir / "compose.test-override.yaml"
    override.write_text(
        "services:\n"
        "  worker-dev:\n"
        f"    container_name: {stack.worker_name}\n"
        f"    image: {stack.worker_image}\n"
        "  worker-firewall-dev:\n"
        f"    container_name: {stack.firewall_name}\n"
        f"    image: {stack.firewall_image}\n"
    )
    stack.override_file = override
    try:
        built = _compose(
            stack, "build", "worker-firewall-dev", "worker-dev", timeout=900
        )
        assert built.returncode == 0, "failed to build dev worker/firewall images"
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
            override.write_text(
                "services:\n"
                "  worker-dev:\n"
                f"    container_name: {stack.worker_name}\n"
                f"    image: {stack.worker_image}\n"
                "    security_opt: !reset []\n"
                "  worker-firewall-dev:\n"
                f"    container_name: {stack.firewall_name}\n"
                f"    image: {stack.firewall_image}\n"
                "    security_opt: !reset []\n"
            )
        up = _compose(stack, "up", "-d", "worker-firewall-dev", "worker-dev", timeout=180)
        assert up.returncode == 0, "failed to start dev worker/firewall"

        def worker_ready() -> bool:
            try:
                response = httpx.get(
                    f"http://127.0.0.1:{stack.port}/healthz", timeout=1
                )
            except httpx.HTTPError:
                return False
            return response.status_code == 200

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
            message="dev firewall health",
        )
        _wait_until(worker_ready, timeout=40, message="dev worker health on loopback")
        yield stack
    finally:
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
            entries.append(
                (
                    str(item.get("source", "")),
                    str(item.get("target", "")),
                    item.get("read_only") is True,
                )
            )
        else:
            parts = str(item).split(":")
            source = parts[0] if parts else ""
            target = parts[1] if len(parts) > 1 else ""
            read_only = len(parts) > 2 and "ro" in parts[2].split(",")
            entries.append((source, target, read_only))
    return entries


def _parse_events(response: httpx.Response) -> list[dict]:
    assert response.status_code == 200, response.text
    events = [json.loads(line) for line in response.iter_lines() if line]
    return events


def _output_text(events: list[dict]) -> str:
    return "".join(
        event["data"] for event in events if event.get("type") == "output"
    )


def _terminal(events: list[dict]) -> list[dict]:
    return [event for event in events if event.get("type") in {"exit", "error"}]


def test_dev_compose_and_runtime_are_separate_authenticated_and_artifact_visible(
    dev_stack: DevStack,
):
    stack = dev_stack
    prod_config_result = _prod_compose(
        stack, "config", "--format", "json", timeout=30
    )
    assert prod_config_result.returncode == 0, prod_config_result.stderr
    prod_config = json.loads(prod_config_result.stdout)
    assert "worker-dev" not in prod_config["services"]
    assert "worker-firewall-dev" not in prod_config["services"]
    assert "worker-dev-control" not in prod_config.get("networks", {})
    assert "worker-dev-egress" not in prod_config.get("networks", {})
    for volume in ("worker_dev_workspace", "worker_dev_home", "worker_dev_firewall_lease"):
        assert volume not in prod_config.get("volumes", {})

    # Production compose must not require the dev token.
    prod_env = dict(stack.env)
    prod_env.pop("WORKER_DEV_AUTH_TOKEN", None)
    prod_without_dev_token = _prod_compose(
        stack, "config", "--quiet", env=prod_env, timeout=30
    )
    assert prod_without_dev_token.returncode == 0, prod_without_dev_token.stderr

    config_result = _compose(
        stack,
        "config",
        "--format",
        "json",
        timeout=30,
        include_override=False,
    )
    assert config_result.returncode == 0, config_result.stderr
    config = json.loads(config_result.stdout)
    services = config["services"]
    worker = services["worker-dev"]
    firewall = services["worker-firewall-dev"]

    assert worker["container_name"] == "worker-dev"
    assert firewall["container_name"] == "worker-firewall-dev"
    assert worker.get("network_mode") == "service:worker-firewall-dev"
    assert not worker.get("ports")
    assert worker["depends_on"]["worker-firewall-dev"]["condition"] == "service_healthy"
    assert "ALL" in worker["cap_drop"]
    assert {cap.removeprefix("CAP_") for cap in worker["cap_add"]} == {
        "SETUID",
        "SETGID",
    }
    assert worker.get("read_only") is True
    assert any(
        "no-new-privileges" in str(option)
        for option in (worker.get("security_opt") or [])
    )
    worker_env = worker["environment"]
    assert worker_env.get("WORKER_AUTH_TOKEN") == DEV_WORKER_TOKEN
    assert json.loads(worker_env.get("WORKER_CREDENTIALS", "{}")) == {
        "DEV_WORKER_CREDENTIAL": DEV_CREDENTIAL_SECRET
    }
    for forbidden in (
        PWA_SECRET,
        PROD_WORKER_TOKEN,
        PROD_CREDENTIAL_SECRET,
        AGENT_SECRET,
    ):
        assert forbidden not in json.dumps(worker_env)
    assert "PWA_AUTH_TOKEN" not in worker_env
    assert "OPENAI_API_KEY" not in worker_env

    worker_mounts = _service_volumes(worker)
    worker_mount_map = {target: (source, ro) for source, target, ro in worker_mounts}
    assert worker_mount_map["/workspace"][0] == "worker_dev_workspace"
    assert worker_mount_map["/home/worker"][0] == "worker_dev_home"
    assert worker_mount_map["/workspace/skills"][1] is True
    assert worker_mount_map["/workspace/bin"][1] is True
    assert worker_mount_map["/workspace/artifacts"][1] is False
    assert worker_mount_map["/run/worker-firewall"] == (
        "worker_dev_firewall_lease",
        True,
    )
    for source, _target, _ro in worker_mounts:
        assert source not in {
            "worker_workspace",
            "worker_home",
            "worker_firewall_lease",
        }
        assert "docker.sock" not in source

    assert set(firewall["cap_add"]) == {"NET_ADMIN"}
    assert "ALL" in firewall["cap_drop"]
    assert firewall.get("read_only") is True
    assert _service_networks(firewall) == {
        "worker-dev-control",
        "worker-dev-egress",
    }
    assert firewall["ports"] == [
        {
            "mode": "ingress",
            "host_ip": "127.0.0.1",
            "target": 8787,
            "published": str(stack.port),
            "protocol": "tcp",
        }
    ]
    firewall_env = firewall["environment"]
    assert firewall_env["FIREWALL_LOOPBACK_FORWARD_SOURCE_IP"] == stack.egress_gateway_ip
    assert firewall_env["FIREWALL_CONTROL_IP"] == stack.control_worker_ip
    assert firewall_env["FIREWALL_AGENT_CONTROL_IP"] == stack.control_host_ip
    assert PROD_WORKER_TOKEN not in json.dumps(firewall_env)
    assert DEV_WORKER_TOKEN not in json.dumps(firewall_env)
    fw_mount_map = {
        target: (source, ro) for source, target, ro in _service_volumes(firewall)
    }
    assert fw_mount_map["/run/worker-firewall"] == (
        "worker_dev_firewall_lease",
        False,
    )

    networks = config["networks"]
    assert networks["worker-dev-control"].get("internal") is True
    assert not networks["worker-dev-egress"].get("internal")
    assert networks["worker-dev-control"]["ipam"]["config"] == [
        {
            "subnet": stack.control_subnet,
            "gateway": stack.control_host_ip,
        }
    ]
    assert networks["worker-dev-egress"]["ipam"]["config"] == [
        {
            "subnet": stack.egress_subnet,
            "gateway": stack.egress_gateway_ip,
        }
    ]
    for volume in (
        "worker_dev_workspace",
        "worker_dev_home",
        "worker_dev_firewall_lease",
    ):
        assert volume in config["volumes"]

    # Missing dev token fails compose interpolation closed (no fallback to prod).
    missing_env = dict(stack.env)
    missing_env.pop("WORKER_DEV_AUTH_TOKEN", None)
    missing = _compose(
        stack, "config", "--quiet", env=missing_env, timeout=30
    )
    assert missing.returncode != 0
    assert "WORKER_DEV_AUTH_TOKEN" in missing.stderr
    assert DEV_WORKER_TOKEN not in missing.stderr
    assert PROD_WORKER_TOKEN not in missing.stderr

    # Runtime separation/mounts/port binding.
    fw_inspect = json.loads(_docker("inspect", stack.firewall_name, check=True).stdout)[0]
    bindings = fw_inspect["HostConfig"]["PortBindings"]
    assert bindings["8787/tcp"] == [{"HostIp": "127.0.0.1", "HostPort": str(stack.port)}]
    assert set(fw_inspect["NetworkSettings"]["Networks"]) == {
        f"{stack.project}_worker-dev-control",
        f"{stack.project}_worker-dev-egress",
    }
    assert not any(
        name in fw_inspect["NetworkSettings"]["Networks"]
        for name in (
            f"{stack.project}_worker-control",
            f"{stack.project}_worker-egress",
            "agent-net",
        )
    )
    fw_env = fw_inspect["Config"]["Env"]
    assert any(item == f"FIREWALL_LOOPBACK_FORWARD_SOURCE_IP={stack.egress_gateway_ip}" for item in fw_env)
    for forbidden in (PWA_SECRET, PROD_WORKER_TOKEN, DEV_WORKER_TOKEN, PROD_CREDENTIAL_SECRET, AGENT_SECRET):
        assert not any(forbidden in item for item in fw_env)

    worker_inspect = json.loads(_docker("inspect", stack.worker_name, check=True).stdout)[0]
    assert worker_inspect["HostConfig"]["NetworkMode"].startswith("container:")
    assert not worker_inspect["HostConfig"].get("PortBindings")
    assert worker_inspect["HostConfig"]["ReadonlyRootfs"] is True
    assert "ALL" in worker_inspect["HostConfig"]["CapDrop"]
    assert {
        cap.removeprefix("CAP_") for cap in worker_inspect["HostConfig"]["CapAdd"]
    } == {"SETUID", "SETGID"}
    assert worker_inspect["Config"]["Image"] == stack.worker_image
    worker_env_runtime = worker_inspect["Config"]["Env"]
    assert any(item == f"WORKER_AUTH_TOKEN={DEV_WORKER_TOKEN}" for item in worker_env_runtime)
    assert any(
        item == f"WORKER_CREDENTIALS={json.dumps({'DEV_WORKER_CREDENTIAL': DEV_CREDENTIAL_SECRET})}"
        for item in worker_env_runtime
    )
    for forbidden in (PWA_SECRET, PROD_WORKER_TOKEN, PROD_CREDENTIAL_SECRET, AGENT_SECRET):
        assert not any(forbidden in item for item in worker_env_runtime)

    worker_mounts_runtime = {
        mount["Destination"]: mount for mount in worker_inspect["Mounts"]
    }
    assert worker_mounts_runtime["/workspace"]["Name"] == f"{stack.project}_worker_dev_workspace"
    assert worker_mounts_runtime["/home/worker"]["Name"] == f"{stack.project}_worker_dev_home"
    assert worker_mounts_runtime["/run/worker-firewall"]["Name"] == (
        f"{stack.project}_worker_dev_firewall_lease"
    )
    assert worker_mounts_runtime["/run/worker-firewall"]["RW"] is False
    assert worker_mounts_runtime["/workspace/artifacts"]["RW"] is True
    assert worker_mounts_runtime["/workspace/skills"]["RW"] is False
    assert worker_mounts_runtime["/workspace/bin"]["RW"] is False

    # Only dev containers/volumes/networks were created; no production ones.
    assert _docker("inspect", f"{stack.prefix}-worker", timeout=10).returncode != 0
    assert _docker("inspect", f"{stack.prefix}-worker-firewall", timeout=10).returncode != 0
    volumes = set(_docker("volume", "ls", "-q", timeout=10).stdout.split())
    for prod_volume in (
        f"{stack.project}_worker_workspace",
        f"{stack.project}_worker_home",
        f"{stack.project}_worker_firewall_lease",
    ):
        assert prod_volume not in volumes
    network_names = set(
        _docker("network", "ls", "--format", "{{.Name}}", timeout=10).stdout.split()
    )
    assert network_names
    for prod_network in (
        f"{stack.project}_worker-control",
        f"{stack.project}_worker-egress",
    ):
        assert prod_network not in network_names

    # Firewall retained default-drop rules plus the explicit dev loopback rule.
    rules = _docker("exec", stack.firewall_name, "iptables", "-S", check=True).stdout
    assert "-P INPUT DROP" in rules
    assert "-P OUTPUT DROP" in rules
    assert "-P FORWARD DROP" in rules
    assert (
        f"-A WORKER-INPUT -s {stack.egress_gateway_ip}/32 -i "
    ) in rules
    assert "-p tcp -m tcp --dport 8787 -m conntrack --ctstate NEW -j ACCEPT" in rules
    assert "-A WORKER-OUTPUT -d 10.0.0.0/8" in rules
    assert "-A WORKER-OUTPUT -d 169.254.0.0/16" in rules
    v6_rules = _docker("exec", stack.firewall_name, "ip6tables", "-S", check=True).stdout
    assert "-P INPUT DROP" in v6_rules
    assert "-P OUTPUT DROP" in v6_rules
    assert "-A INPUT -i lo -j ACCEPT" in v6_rules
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
    fw_no_new_privs = _docker(
        "exec",
        stack.firewall_name,
        "awk",
        "/^NoNewPrivs:/ {print $2}",
        "/proc/1/status",
        check=True,
    ).stdout.strip()
    assert fw_no_new_privs == "1"

    # Loopback endpoint is authenticated with the dev token only.
    base_url = f"http://127.0.0.1:{stack.port}"
    assert httpx.get(f"{base_url}/healthz", timeout=5).status_code == 200
    for headers in (
        {},
        {"Authorization": f"Bearer {PROD_WORKER_TOKEN}"},
        {"Authorization": "Bearer wrong-token"},
    ):
        response = httpx.post(
            f"{base_url}/exec",
            headers=headers,
            json={"command": "echo should-not-run"},
            timeout=5,
        )
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "unauthorized"

    artifact_name = f"dev-artifact-{uuid.uuid4().hex[:8]}.txt"
    command = (
        "printf 'uid=%s\\n' \"$(id -u)\"; "
        "printf 'no-new-privs=%s\\n' \"$(awk '/^NoNewPrivs:/{print $2}' /proc/self/status)\"; "
        "printf 'cred=%s\\n' \"${DEV_WORKER_CREDENTIAL:+present}\"; "
        "printf 'prod-cred=%s\\n' \"${PROD_WORKER_CREDENTIAL:-absent}\"; "
        "printf 'pwa=%s\\n' \"${PWA_AUTH_TOKEN:-absent}\"; "
        "printf 'token=%s\\n' \"${WORKER_AUTH_TOKEN:-absent}\"; "
        "printf 'dev-token=%s\\n' \"${WORKER_DEV_AUTH_TOKEN:-absent}\"; "
        "printf 'lease=%s\\n' \"$(test -f /run/worker-firewall/lease.json && echo present || echo missing)\"; "
        f"printf 'dev-deliverable' > /workspace/artifacts/{artifact_name}; "
        "echo ARTIFACT_WRITTEN"
    )
    with httpx.Client(timeout=30) as client:
        with client.stream(
            "POST",
            f"{base_url}/exec",
            headers={"Authorization": f"Bearer {DEV_WORKER_TOKEN}"},
            json={"command": command},
        ) as response:
            events = _parse_events(response)
    assert events[0] == {"type": "started"}
    assert _terminal(events) == [{"type": "exit", "exit_code": 0}]
    output = _output_text(events)
    assert "uid=1000\n" in output
    assert "no-new-privs=1\n" in output
    assert "cred=present\n" in output
    assert "prod-cred=absent\n" in output
    assert "pwa=absent\n" in output
    assert "token=absent\n" in output
    assert "dev-token=absent\n" in output
    assert "lease=present\n" in output
    assert "ARTIFACT_WRITTEN\n" in output
    for secret in (
        PWA_SECRET,
        PROD_WORKER_TOKEN,
        DEV_WORKER_TOKEN,
        PROD_CREDENTIAL_SECRET,
        DEV_CREDENTIAL_SECRET,
        AGENT_SECRET,
    ):
        assert secret not in output
    assert (stack.artifacts_dir / artifact_name).read_text() == "dev-deliverable"


def test_dev_rule_loss_fences_active_command_and_recovers(dev_stack: DevStack):
    stack = dev_stack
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
    tick_name = f"dev-fence-ticks-{uuid.uuid4().hex[:8]}.log"
    tick_path = stack.artifacts_dir / tick_name
    command = (
        f"( setsid bash -c 'while :; do echo tick >> /workspace/artifacts/{tick_name}; "
        "sleep 0.05; done' >/dev/null 2>&1 < /dev/null & ); sleep 30"
    )
    payload = json.dumps(
        {
            "host": "127.0.0.1",
            "port": stack.port,
            "token": DEV_WORKER_TOKEN,
            "command": command,
            "timeout": 15,
        }
    )
    stream_process = subprocess.Popen(
        [sys.executable, "-c", STREAM_CLIENT, payload],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert stream_process.stdout is not None
        first = stream_process.stdout.readline()
        assert first.startswith("STATUS 200"), first
        started = False
        for _ in range(20):
            line = stream_process.stdout.readline()
            if line.strip() == '{"type":"started"}':
                started = True
                break
        assert started
        _wait_until(
            lambda: tick_path.exists() and tick_path.stat().st_size > 0,
            timeout=10,
            message="active detached dev command tick",
        )
        size_before = tick_path.stat().st_size
        time.sleep(0.4)
        assert tick_path.stat().st_size > size_before

        flushed = _docker("exec", stack.firewall_name, "iptables", "-F", timeout=10)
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
            "detached dev command kept running after firewall lease loss"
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
        assert not terminals or terminals[0]["code"] in {"cleanup_failed", "shutdown"}
        stopped_size = tick_path.stat().st_size
        time.sleep(0.5)
        assert tick_path.stat().st_size == stopped_size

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
            message="dev firewall restart after rule loss",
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
            message="recovered dev firewall health",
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
            message="dev worker restart after lease loss",
        )
        def recovered_ready() -> bool:
            try:
                response = httpx.get(
                    f"http://127.0.0.1:{stack.port}/healthz", timeout=2
                )
            except httpx.HTTPError:
                response = None
            if response is not None and response.status_code == 200:
                return True
            status = _docker(
                "inspect",
                "-f",
                "{{.State.Status}}",
                stack.worker_name,
                timeout=5,
            ).stdout.strip()
            error = _docker(
                "inspect",
                "-f",
                "{{.State.Error}}",
                stack.worker_name,
                timeout=5,
            ).stdout.strip()
            if status == "exited" and "cannot join network namespace" in error:
                # Docker can race a worker restart against the firewall's own
                # restart and leave the worker exited without retrying. Once
                # the firewall is healthy (waited for above), retry the start
                # like the Docker/operator recovery path.
                _docker("start", stack.worker_name, timeout=10)
            return False

        try:
            _wait_until(
                recovered_ready,
                timeout=45,
                message="recovered dev worker health",
            )
        except AssertionError as exc:
            fw_logs = _docker("logs", stack.firewall_name, timeout=10)
            worker_logs = _docker("logs", stack.worker_name, timeout=10)
            fw_state = _docker(
                "inspect",
                "-f",
                "{{.State.Status}} {{.State.Health.Status}} {{.RestartCount}}",
                stack.firewall_name,
                timeout=5,
            )
            worker_state = _docker(
                "inspect",
                "-f",
                "{{.State.Status}} {{.RestartCount}}",
                stack.worker_name,
                timeout=5,
            )
            raise AssertionError(
                f"{exc}\nfw_state={fw_state.stdout!r} worker_state={worker_state.stdout!r}\n"
                f"fw_logs={fw_logs.stderr[-2000:]!r}\nworker_logs={worker_logs.stderr[-2000:]!r}"
            ) from exc
        with httpx.Client(timeout=30) as client:
            with client.stream(
                "POST",
                f"http://127.0.0.1:{stack.port}/exec",
                headers={"Authorization": f"Bearer {DEV_WORKER_TOKEN}"},
                json={"command": "printf 'recovered\\n'"},
            ) as response:
                events = _parse_events(response)
        assert _output_text(events) == "recovered\n"
        assert _terminal(events) == [{"type": "exit", "exit_code": 0}]
    finally:
        if stream_process.poll() is None:
            stream_process.kill()
            stream_process.wait(timeout=5)
