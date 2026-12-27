from __future__ import annotations

import ipaddress
import math
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from skill_worker.lease import check_lease, clear_lease, write_lease

DEFAULT_LEASE_PATH = "/run/worker-firewall/lease.json"
DEFAULT_DNS_RESOLVERS = ("1.1.1.1", "8.8.8.8")
BLOCKED_IPV4_NETWORKS = (
    "0.0.0.0/8",
    "10.0.0.0/8",
    "100.64.0.0/10",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "172.16.0.0/12",
    "192.0.0.0/24",
    "192.0.2.0/24",
    "192.88.99.0/24",
    "192.168.0.0/16",
    "198.18.0.0/15",
    "198.51.100.0/24",
    "203.0.113.0/24",
    "224.0.0.0/3",
)
_BLOCKED_NETWORKS = tuple(
    ipaddress.IPv4Network(cidr) for cidr in BLOCKED_IPV4_NETWORKS
)
_INTERFACE_NAME = re.compile(r"^[A-Za-z0-9_.:-]+$")
_REJECT = "REJECT --reject-with icmp-port-unreachable"


class FirewallError(RuntimeError):
    """Firewall setup or verification failed; the lease must stay withheld."""


class FirewallConfigError(ValueError):
    """Firewall configuration is missing or invalid; startup must fail closed."""


def is_blocked_ipv4(value: ipaddress.IPv4Address) -> bool:
    return any(value in network for network in _BLOCKED_NETWORKS)


def _parse_ipv4(raw: str, name: str) -> str:
    try:
        address = ipaddress.IPv4Address(raw)
    except (ipaddress.AddressValueError, ValueError) as exc:
        raise FirewallConfigError(f"{name} must be a valid IPv4 address") from exc
    if (
        address.is_loopback
        or address.is_unspecified
        or address.is_multicast
        or address == ipaddress.IPv4Address("255.255.255.255")
    ):
        raise FirewallConfigError(f"{name} must not be a loopback/reserved address")
    return str(address)


def _parse_interface_name(raw: str, name: str) -> str:
    if not isinstance(raw, str) or not _INTERFACE_NAME.match(raw):
        raise FirewallConfigError(f"{name} must be a valid interface name")
    return raw


def _parse_positive_float(raw: str, name: str) -> float:
    try:
        value = float(raw)
    except ValueError as exc:
        raise FirewallConfigError(f"{name} must be a number") from exc
    if not math.isfinite(value) or value <= 0:
        raise FirewallConfigError(f"{name} must be a positive finite number")
    return value


def _parse_port(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise FirewallConfigError("FIREWALL_CONTROL_PORT must be an integer") from exc
    if not 1 <= value <= 65535:
        raise FirewallConfigError(
            "FIREWALL_CONTROL_PORT must be between 1 and 65535"
        )
    return value


@dataclass(frozen=True)
class FirewallConfig:
    control_ip: str
    agent_control_ip: str
    control_port: int = 8787
    control_interface: str | None = None
    egress_interface: str | None = None
    loopback_forward_source_ip: str | None = None
    dns_resolvers: tuple[str, ...] = DEFAULT_DNS_RESOLVERS
    lease_path: Path = Path(DEFAULT_LEASE_PATH)
    lease_refresh_seconds: float = 2.0
    lease_max_age_seconds: float = 10.0

    def __post_init__(self) -> None:
        control = _parse_ipv4(self.control_ip, "FIREWALL_CONTROL_IP")
        agent = _parse_ipv4(self.agent_control_ip, "FIREWALL_AGENT_CONTROL_IP")
        if control == agent:
            raise FirewallConfigError(
                "FIREWALL_CONTROL_IP and FIREWALL_AGENT_CONTROL_IP must differ"
            )
        object.__setattr__(self, "control_ip", control)
        object.__setattr__(self, "agent_control_ip", agent)
        if (
            isinstance(self.control_port, bool)
            or not isinstance(self.control_port, int)
            or not 1 <= self.control_port <= 65535
        ):
            raise FirewallConfigError(
                "FIREWALL_CONTROL_PORT must be between 1 and 65535"
            )
        if self.control_interface is not None:
            object.__setattr__(
                self,
                "control_interface",
                _parse_interface_name(
                    self.control_interface, "FIREWALL_CONTROL_INTERFACE"
                ),
            )
        if self.egress_interface is not None:
            object.__setattr__(
                self,
                "egress_interface",
                _parse_interface_name(
                    self.egress_interface, "FIREWALL_EGRESS_INTERFACE"
                ),
            )
        if self.loopback_forward_source_ip is not None:
            object.__setattr__(
                self,
                "loopback_forward_source_ip",
                _parse_ipv4(
                    self.loopback_forward_source_ip,
                    "FIREWALL_LOOPBACK_FORWARD_SOURCE_IP",
                ),
            )
        resolvers = tuple(self.dns_resolvers)
        if not resolvers:
            raise FirewallConfigError("FIREWALL_DNS_RESOLVERS must not be empty")
        validated_resolvers: list[str] = []
        for resolver in resolvers:
            address_text = _parse_ipv4(resolver, "FIREWALL_DNS_RESOLVERS")
            address = ipaddress.IPv4Address(address_text)
            if is_blocked_ipv4(address):
                raise FirewallConfigError(
                    "FIREWALL_DNS_RESOLVERS must contain only public IPv4 resolvers"
                )
            validated_resolvers.append(address_text)
        object.__setattr__(self, "dns_resolvers", tuple(validated_resolvers))
        if not isinstance(self.lease_path, Path):
            object.__setattr__(self, "lease_path", Path(self.lease_path))
        if not os.fspath(self.lease_path).strip():
            raise FirewallConfigError("FIREWALL_LEASE_PATH must be non-empty")
        if (
            isinstance(self.lease_refresh_seconds, bool)
            or not isinstance(self.lease_refresh_seconds, (int, float))
            or not math.isfinite(self.lease_refresh_seconds)
            or self.lease_refresh_seconds <= 0
        ):
            raise FirewallConfigError(
                "FIREWALL_LEASE_REFRESH_SECONDS must be a positive finite number"
            )
        if (
            isinstance(self.lease_max_age_seconds, bool)
            or not isinstance(self.lease_max_age_seconds, (int, float))
            or not math.isfinite(self.lease_max_age_seconds)
            or self.lease_max_age_seconds <= 0
        ):
            raise FirewallConfigError(
                "FIREWALL_LEASE_MAX_AGE_SECONDS must be a positive finite number"
            )
        if self.lease_max_age_seconds <= self.lease_refresh_seconds:
            raise FirewallConfigError(
                "FIREWALL_LEASE_MAX_AGE_SECONDS must exceed FIREWALL_LEASE_REFRESH_SECONDS"
            )


def firewall_config_from_env(
    env: Mapping[str, str] | None = None,
) -> FirewallConfig:
    source = os.environ if env is None else env
    control_ip = source.get("FIREWALL_CONTROL_IP")
    agent_ip = source.get("FIREWALL_AGENT_CONTROL_IP")
    if control_ip is None or not control_ip.strip():
        raise FirewallConfigError("FIREWALL_CONTROL_IP is required")
    if agent_ip is None or not agent_ip.strip():
        raise FirewallConfigError("FIREWALL_AGENT_CONTROL_IP is required")
    control_port = _parse_port(source.get("FIREWALL_CONTROL_PORT", "8787"))
    control_interface = source.get("FIREWALL_CONTROL_INTERFACE") or None
    egress_interface = source.get("FIREWALL_EGRESS_INTERFACE") or None
    raw_loopback_forward = source.get("FIREWALL_LOOPBACK_FORWARD_SOURCE_IP")
    loopback_forward_source_ip = (
        raw_loopback_forward.strip()
        if isinstance(raw_loopback_forward, str) and raw_loopback_forward.strip()
        else None
    )
    raw_resolvers = source.get("FIREWALL_DNS_RESOLVERS")
    if raw_resolvers is None:
        resolvers = DEFAULT_DNS_RESOLVERS
    else:
        resolvers = tuple(
            part.strip() for part in raw_resolvers.split(",") if part.strip()
        )
    lease_path_raw = source.get("FIREWALL_LEASE_PATH", DEFAULT_LEASE_PATH)
    if not isinstance(lease_path_raw, str) or not lease_path_raw.strip():
        raise FirewallConfigError("FIREWALL_LEASE_PATH must be non-empty")
    refresh = _parse_positive_float(
        source.get("FIREWALL_LEASE_REFRESH_SECONDS", "2"),
        "FIREWALL_LEASE_REFRESH_SECONDS",
    )
    max_age = _parse_positive_float(
        source.get("FIREWALL_LEASE_MAX_AGE_SECONDS", "10"),
        "FIREWALL_LEASE_MAX_AGE_SECONDS",
    )
    return FirewallConfig(
        control_ip=control_ip.strip(),
        agent_control_ip=agent_ip.strip(),
        control_port=control_port,
        control_interface=control_interface,
        egress_interface=egress_interface,
        loopback_forward_source_ip=loopback_forward_source_ip,
        dns_resolvers=resolvers,
        lease_path=Path(lease_path_raw.strip()),
        lease_refresh_seconds=refresh,
        lease_max_age_seconds=max_age,
    )


def _ipv4_host(ip: str) -> str:
    return f"{ipaddress.IPv4Address(ip)}/32"


def _ipv4_rules_by_chain(
    config: FirewallConfig,
    control_interface: str,
    egress_interface: str,
) -> dict[str, list[str]]:
    control = _parse_interface_name(
        control_interface, "FIREWALL_CONTROL_INTERFACE"
    )
    egress = _parse_interface_name(egress_interface, "FIREWALL_EGRESS_INTERFACE")
    if control == egress:
        raise FirewallError("control and egress interfaces must differ")
    agent = _ipv4_host(config.agent_control_ip)
    input_rules = [
        "-i lo -j ACCEPT",
        f"-i {control} -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT",
        (
            f"-s {agent} -i {control} -p tcp -m tcp --dport {config.control_port} "
            "-m conntrack --ctstate NEW -j ACCEPT"
        ),
        f"-i {egress} -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT",
    ]
    if config.loopback_forward_source_ip is not None:
        input_rules.append(
            (
                f"-s {_ipv4_host(config.loopback_forward_source_ip)} -i {egress} "
                f"-p tcp -m tcp --dport {config.control_port} "
                "-m conntrack --ctstate NEW -j ACCEPT"
            )
        )
    input_rules.append("-j DROP")
    output_rules = [
        "-o lo -j ACCEPT",
        f"-o {control} -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT",
        f"-o {control} -j {_REJECT}",
        f"-o {egress} -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT",
    ]
    for resolver in config.dns_resolvers:
        destination = _ipv4_host(resolver)
        output_rules.append(
            f"-d {destination} -o {egress} -p udp -m udp --dport 53 "
            "-m conntrack --ctstate NEW -j ACCEPT"
        )
        output_rules.append(
            f"-d {destination} -o {egress} -p tcp -m tcp --dport 53 "
            "-m conntrack --ctstate NEW -j ACCEPT"
        )
    for cidr in BLOCKED_IPV4_NETWORKS:
        output_rules.append(f"-d {cidr} -o {egress} -j {_REJECT}")
    output_rules.extend(
        [
            f"-o {egress} -j ACCEPT",
            "-j DROP",
        ]
    )
    return {
        "INPUT": ["-j WORKER-INPUT"],
        "OUTPUT": ["-j WORKER-OUTPUT"],
        "FORWARD": ["-j WORKER-FORWARD"],
        "WORKER-INPUT": input_rules,
        "WORKER-OUTPUT": output_rules,
        "WORKER-FORWARD": ["-j DROP"],
    }


def render_ipv4_rules(
    config: FirewallConfig,
    control_interface: str,
    egress_interface: str,
) -> str:
    rules = _ipv4_rules_by_chain(config, control_interface, egress_interface)
    lines = [
        "*filter",
        ":INPUT DROP [0:0]",
        ":FORWARD DROP [0:0]",
        ":OUTPUT DROP [0:0]",
        ":WORKER-INPUT - [0:0]",
        ":WORKER-OUTPUT - [0:0]",
        ":WORKER-FORWARD - [0:0]",
    ]
    for chain in ("INPUT", "OUTPUT", "FORWARD"):
        for suffix in rules[chain]:
            lines.append(f"-A {chain} {suffix}")
    for chain in ("WORKER-INPUT", "WORKER-OUTPUT", "WORKER-FORWARD"):
        for suffix in rules[chain]:
            lines.append(f"-A {chain} {suffix}")
    lines.append("COMMIT")
    return "\n".join(lines) + "\n"


def render_ipv6_rules() -> str:
    return "\n".join(
        [
            "*filter",
            ":INPUT DROP [0:0]",
            ":FORWARD DROP [0:0]",
            ":OUTPUT DROP [0:0]",
            "-A INPUT -i lo -j ACCEPT",
            "-A OUTPUT -o lo -j ACCEPT",
            "COMMIT",
        ]
    ) + "\n"


def _parse_kernel_ruleset(
    actual: str,
) -> tuple[dict[str, str], set[str], dict[str, list[str]]] | None:
    policies: dict[str, str] = {}
    custom_chains: set[str] = set()
    rules: dict[str, list[str]] = {}
    for raw in actual.splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            tokens = shlex.split(line)
        except ValueError:
            return None
        if not tokens:
            continue
        if tokens[0] == "-P" and len(tokens) == 3:
            policies[tokens[1]] = tokens[2]
        elif tokens[0] == "-N" and len(tokens) == 2:
            custom_chains.add(tokens[1])
        elif tokens[0] == "-A" and len(tokens) >= 3:
            rules.setdefault(tokens[1], []).append(" ".join(tokens))
        else:
            return None
    return policies, custom_chains, rules


def _canonical_rule(chain: str, suffix: str) -> str:
    return " ".join(["-A", chain, *shlex.split(suffix)])


def verify_ipv4_ruleset(
    actual: str,
    config: FirewallConfig,
    control_interface: str,
    egress_interface: str,
) -> bool:
    parsed = _parse_kernel_ruleset(actual)
    if parsed is None:
        return False
    policies, custom_chains, rules = parsed
    if policies != {"INPUT": "DROP", "FORWARD": "DROP", "OUTPUT": "DROP"}:
        return False
    if custom_chains != {"WORKER-INPUT", "WORKER-OUTPUT", "WORKER-FORWARD"}:
        return False
    expected = _ipv4_rules_by_chain(config, control_interface, egress_interface)
    expected_rules = {
        chain: [_canonical_rule(chain, suffix) for suffix in suffixes]
        for chain, suffixes in expected.items()
    }
    if set(rules) - set(expected_rules):
        return False
    for chain, expected_lines in expected_rules.items():
        if rules.get(chain, []) != expected_lines:
            return False
    return True


def verify_ipv6_ruleset(actual: str) -> bool:
    parsed = _parse_kernel_ruleset(actual)
    if parsed is None:
        return False
    policies, custom_chains, rules = parsed
    if policies != {"INPUT": "DROP", "FORWARD": "DROP", "OUTPUT": "DROP"}:
        return False
    if custom_chains:
        return False
    expected = {
        "INPUT": ["-A INPUT -i lo -j ACCEPT"],
        "OUTPUT": ["-A OUTPUT -o lo -j ACCEPT"],
    }
    if rules != expected:
        return False
    return True


def _run_command(
    args: list[str], *, input_text: str | None = None, timeout: float = 15.0
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            args,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise FirewallError(f"failed to run {args[0]}") from exc


def _discover_addresses() -> dict[str, set[str]]:
    result = _run_command(["ip", "-4", "-o", "addr", "show"])
    if result.returncode != 0:
        raise FirewallError("failed to inspect IPv4 interfaces")
    addresses: dict[str, set[str]] = {}
    for line in result.stdout.splitlines():
        tokens = line.split()
        if "inet" not in tokens:
            continue
        inet_index = tokens.index("inet")
        if inet_index < 2 or inet_index + 1 >= len(tokens):
            continue
        interface = tokens[1].split("@", 1)[0]
        try:
            address = str(ipaddress.IPv4Interface(tokens[inet_index + 1]).ip)
        except ValueError:
            continue
        addresses.setdefault(interface, set()).add(address)
    return addresses


def _default_route_interfaces() -> set[str]:
    result = _run_command(["ip", "-4", "route", "show", "default"])
    if result.returncode != 0:
        raise FirewallError("failed to inspect default IPv4 route")
    interfaces: set[str] = set()
    for line in result.stdout.splitlines():
        tokens = line.split()
        if "dev" in tokens:
            index = tokens.index("dev")
            if index + 1 < len(tokens):
                interfaces.add(tokens[index + 1])
    return interfaces


def resolve_interfaces(config: FirewallConfig) -> tuple[str, str]:
    addresses = _discover_addresses()
    control_interface = config.control_interface
    if control_interface is None:
        matches = [
            interface
            for interface, ips in addresses.items()
            if config.control_ip in ips
        ]
        if len(matches) != 1:
            raise FirewallError("could not identify the control interface")
        control_interface = matches[0]
    elif config.control_ip not in addresses.get(control_interface, set()):
        raise FirewallError(
            "FIREWALL_CONTROL_INTERFACE does not have FIREWALL_CONTROL_IP"
        )
    default_interfaces = _default_route_interfaces()
    egress_interface = config.egress_interface
    if egress_interface is None:
        if len(default_interfaces) != 1:
            raise FirewallError("could not identify a single egress interface")
        egress_interface = next(iter(default_interfaces))
    elif egress_interface not in default_interfaces:
        raise FirewallError(
            "FIREWALL_EGRESS_INTERFACE is not the default-route interface"
        )
    if control_interface == egress_interface:
        raise FirewallError("control and egress interfaces must differ")
    if "lo" in {control_interface, egress_interface}:
        raise FirewallError("control and egress interfaces must not be loopback")
    return control_interface, egress_interface


def _read_kernel_ruleset(command: str) -> str:
    result = _run_command([command, "-S"])
    if result.returncode != 0:
        raise FirewallError(f"failed to read {command} ruleset")
    return result.stdout


def _install_family(command: str, restore_command: str, rules: str) -> None:
    flush = _run_command([command, "-F"])
    if flush.returncode != 0:
        raise FirewallError(f"failed to flush {command} rules")
    delete = _run_command([command, "-X"])
    if delete.returncode != 0:
        raise FirewallError(f"failed to clear {command} chains")
    restore = _run_command([restore_command], input_text=rules)
    if restore.returncode != 0:
        raise FirewallError(f"failed to install {command} rules")


def install_rules(
    config: FirewallConfig,
    control_interface: str,
    egress_interface: str,
) -> None:
    _install_family(
        "iptables",
        "iptables-restore",
        render_ipv4_rules(config, control_interface, egress_interface),
    )
    _install_family("ip6tables", "ip6tables-restore", render_ipv6_rules())


def verify_current_rules(
    config: FirewallConfig,
    control_interface: str,
    egress_interface: str,
) -> bool:
    actual_v4 = _read_kernel_ruleset("iptables")
    if not verify_ipv4_ruleset(
        actual_v4, config, control_interface, egress_interface
    ):
        return False
    actual_v6 = _read_kernel_ruleset("ip6tables")
    return verify_ipv6_ruleset(actual_v6)


def _healthcheck() -> int:
    try:
        config = firewall_config_from_env()
        control_interface, egress_interface = resolve_interfaces(config)
        if not verify_current_rules(config, control_interface, egress_interface):
            print(
                "skill-worker firewall: ruleset verification failed",
                file=sys.stderr,
            )
            return 1
        lease = check_lease(
            config.lease_path, config.lease_max_age_seconds
        )
        if not lease.fresh:
            print(
                f"skill-worker firewall: lease is not fresh ({lease.reason})",
                file=sys.stderr,
            )
            return 1
        return 0
    except (FirewallConfigError, FirewallError) as exc:
        print(f"skill-worker firewall: {exc}", file=sys.stderr)
        return 1


def _run_watchdog() -> int:
    raw_lease = os.environ.get("FIREWALL_LEASE_PATH", DEFAULT_LEASE_PATH)
    if isinstance(raw_lease, str) and raw_lease.strip():
        clear_lease(raw_lease.strip())
    else:
        clear_lease(DEFAULT_LEASE_PATH)
    try:
        config = firewall_config_from_env()
    except FirewallConfigError as exc:
        print(f"skill-worker firewall: {exc}", file=sys.stderr)
        return 2
    clear_lease(config.lease_path)
    stop_event = threading.Event()

    def request_stop(_signum, _frame) -> None:
        stop_event.set()

    for signum in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(signum, request_stop)
        except (ValueError, OSError):
            pass
    try:
        config.lease_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        print("skill-worker firewall: lease directory is not writable", file=sys.stderr)
        return 1
    try:
        control_interface, egress_interface = resolve_interfaces(config)
        install_rules(config, control_interface, egress_interface)
        sequence = 0
        while not stop_event.is_set():
            current = resolve_interfaces(config)
            if current != (control_interface, egress_interface):
                raise FirewallError("network interfaces changed")
            if not verify_current_rules(
                config, control_interface, egress_interface
            ):
                raise FirewallError("ruleset verification failed")
            sequence += 1
            try:
                write_lease(config.lease_path, sequence)
            except (OSError, ValueError):
                raise FirewallError("failed to write firewall lease") from None
            if sequence == 1:
                print(
                    "skill-worker firewall: rules verified; lease active",
                    file=sys.stderr,
                )
            if stop_event.wait(config.lease_refresh_seconds):
                break
        clear_lease(config.lease_path)
        return 0
    except FirewallError as exc:
        clear_lease(config.lease_path)
        print(f"skill-worker firewall: {exc}", file=sys.stderr)
        return 1
    except Exception:
        clear_lease(config.lease_path)
        print("skill-worker firewall: watchdog failed", file=sys.stderr)
        return 1


def _enable_no_new_privs() -> None:
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(38, 1, 0, 0, 0) != 0:
            raise OSError("prctl failed")
    except OSError as exc:
        raise FirewallError("failed to apply no-new-privileges") from exc


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    mode = args[0] if args else "run"
    try:
        _enable_no_new_privs()
    except FirewallError as exc:
        print(f"skill-worker firewall: {exc}", file=sys.stderr)
        return 1
    if mode == "run":
        return _run_watchdog()
    if mode == "healthcheck":
        return _healthcheck()
    print("usage: firewall [run|healthcheck]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
