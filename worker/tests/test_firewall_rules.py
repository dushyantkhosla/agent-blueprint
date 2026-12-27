from __future__ import annotations

import pytest

from skill_worker.firewall import (
    FirewallConfig,
    FirewallConfigError,
    firewall_config_from_env,
    render_ipv4_rules,
    render_ipv6_rules,
    verify_ipv4_ruleset,
    verify_ipv6_ruleset,
)

SPEC_BLOCKED_CIDRS = [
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
]


def _base_config(**overrides) -> FirewallConfig:
    values = {
        "control_ip": "172.30.0.10",
        "agent_control_ip": "172.30.0.2",
        "control_port": 8787,
        "dns_resolvers": ("1.1.1.1", "8.8.8.8"),
        "lease_path": "/run/worker-firewall/lease.json",
        "lease_refresh_seconds": 2.0,
        "lease_max_age_seconds": 10.0,
    }
    values.update(overrides)
    return FirewallConfig(**values)


def _expected_input_rules() -> list[str]:
    return [
        "-A WORKER-INPUT -i lo -j ACCEPT",
        "-A WORKER-INPUT -i eth0 -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT",
        "-A WORKER-INPUT -s 172.30.0.2/32 -i eth0 -p tcp -m tcp --dport 8787 -m conntrack --ctstate NEW -j ACCEPT",
        "-A WORKER-INPUT -i eth1 -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT",
        "-A WORKER-INPUT -j DROP",
    ]


def _expected_output_rules() -> list[str]:
    rules = [
        "-A WORKER-OUTPUT -o lo -j ACCEPT",
        "-A WORKER-OUTPUT -o eth0 -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT",
        "-A WORKER-OUTPUT -o eth0 -j REJECT --reject-with icmp-port-unreachable",
        "-A WORKER-OUTPUT -o eth1 -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT",
    ]
    for resolver in ("1.1.1.1", "8.8.8.8"):
        rules.append(
            f"-A WORKER-OUTPUT -d {resolver}/32 -o eth1 -p udp -m udp --dport 53 -m conntrack --ctstate NEW -j ACCEPT"
        )
        rules.append(
            f"-A WORKER-OUTPUT -d {resolver}/32 -o eth1 -p tcp -m tcp --dport 53 -m conntrack --ctstate NEW -j ACCEPT"
        )
    for cidr in SPEC_BLOCKED_CIDRS:
        rules.append(
            f"-A WORKER-OUTPUT -d {cidr} -o eth1 -j REJECT --reject-with icmp-port-unreachable"
        )
    rules.extend(
        [
            "-A WORKER-OUTPUT -o eth1 -j ACCEPT",
            "-A WORKER-OUTPUT -j DROP",
        ]
    )
    return rules


def _canonical_kernel_rules() -> str:
    lines = [
        "-P INPUT DROP",
        "-P FORWARD DROP",
        "-P OUTPUT DROP",
        "-N WORKER-FORWARD",
        "-N WORKER-INPUT",
        "-N WORKER-OUTPUT",
        "-A INPUT -j WORKER-INPUT",
        "-A FORWARD -j WORKER-FORWARD",
        "-A OUTPUT -j WORKER-OUTPUT",
        *_expected_input_rules(),
        *_expected_output_rules(),
        "-A WORKER-FORWARD -j DROP",
    ]
    return "\n".join(lines) + "\n"


def test_firewall_config_defaults_and_validation():
    config = firewall_config_from_env(
        {
            "FIREWALL_CONTROL_IP": "172.30.0.10",
            "FIREWALL_AGENT_CONTROL_IP": "172.30.0.2",
        }
    )
    assert config.control_port == 8787
    assert config.dns_resolvers == ("1.1.1.1", "8.8.8.8")
    assert str(config.lease_path) == "/run/worker-firewall/lease.json"
    assert config.lease_refresh_seconds == 2.0
    assert config.lease_max_age_seconds == 10.0
    assert config.loopback_forward_source_ip is None

    configured = firewall_config_from_env(
        {
            "FIREWALL_CONTROL_IP": "172.30.0.10",
            "FIREWALL_AGENT_CONTROL_IP": "172.30.0.2",
            "FIREWALL_CONTROL_PORT": "9000",
            "FIREWALL_CONTROL_INTERFACE": "eth0",
            "FIREWALL_EGRESS_INTERFACE": "eth1",
            "FIREWALL_DNS_RESOLVERS": "9.9.9.9, 149.112.112.112",
            "FIREWALL_LEASE_PATH": "/tmp/lease.json",
            "FIREWALL_LEASE_REFRESH_SECONDS": "1",
            "FIREWALL_LEASE_MAX_AGE_SECONDS": "4",
            "FIREWALL_LOOPBACK_FORWARD_SOURCE_IP": "172.31.0.1",
        }
    )
    assert configured.control_interface == "eth0"
    assert configured.egress_interface == "eth1"
    assert configured.control_port == 9000
    assert configured.dns_resolvers == ("9.9.9.9", "149.112.112.112")
    assert str(configured.lease_path) == "/tmp/lease.json"
    assert configured.lease_refresh_seconds == 1.0
    assert configured.lease_max_age_seconds == 4.0
    assert configured.loopback_forward_source_ip == "172.31.0.1"


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"FIREWALL_CONTROL_IP": "172.30.0.10"},
        {"FIREWALL_AGENT_CONTROL_IP": "172.30.0.2"},
        {
            "FIREWALL_CONTROL_IP": "not-an-ip",
            "FIREWALL_AGENT_CONTROL_IP": "172.30.0.2",
        },
        {
            "FIREWALL_CONTROL_IP": "172.30.0.10",
            "FIREWALL_AGENT_CONTROL_IP": "172.30.0.10",
        },
        {
            "FIREWALL_CONTROL_IP": "127.0.0.1",
            "FIREWALL_AGENT_CONTROL_IP": "172.30.0.2",
        },
        {
            "FIREWALL_CONTROL_IP": "172.30.0.10",
            "FIREWALL_AGENT_CONTROL_IP": "172.30.0.2",
            "FIREWALL_CONTROL_PORT": "0",
        },
        {
            "FIREWALL_CONTROL_IP": "172.30.0.10",
            "FIREWALL_AGENT_CONTROL_IP": "172.30.0.2",
            "FIREWALL_CONTROL_PORT": "70000",
        },
        {
            "FIREWALL_CONTROL_IP": "172.30.0.10",
            "FIREWALL_AGENT_CONTROL_IP": "172.30.0.2",
            "FIREWALL_DNS_RESOLVERS": "",
        },
        {
            "FIREWALL_CONTROL_IP": "172.30.0.10",
            "FIREWALL_AGENT_CONTROL_IP": "172.30.0.2",
            "FIREWALL_DNS_RESOLVERS": "1.1.1.1,10.0.0.53",
        },
        {
            "FIREWALL_CONTROL_IP": "172.30.0.10",
            "FIREWALL_AGENT_CONTROL_IP": "172.30.0.2",
            "FIREWALL_DNS_RESOLVERS": "127.0.0.1",
        },
        {
            "FIREWALL_CONTROL_IP": "172.30.0.10",
            "FIREWALL_AGENT_CONTROL_IP": "172.30.0.2",
            "FIREWALL_DNS_RESOLVERS": "169.254.169.254",
        },
        {
            "FIREWALL_CONTROL_IP": "172.30.0.10",
            "FIREWALL_AGENT_CONTROL_IP": "172.30.0.2",
            "FIREWALL_DNS_RESOLVERS": "2606:4700:4700::1111",
        },
        {
            "FIREWALL_CONTROL_IP": "172.30.0.10",
            "FIREWALL_AGENT_CONTROL_IP": "172.30.0.2",
            "FIREWALL_LEASE_PATH": " ",
        },
        {
            "FIREWALL_CONTROL_IP": "172.30.0.10",
            "FIREWALL_AGENT_CONTROL_IP": "172.30.0.2",
            "FIREWALL_LEASE_REFRESH_SECONDS": "0",
        },
        {
            "FIREWALL_CONTROL_IP": "172.30.0.10",
            "FIREWALL_AGENT_CONTROL_IP": "172.30.0.2",
            "FIREWALL_LEASE_REFRESH_SECONDS": "10",
            "FIREWALL_LEASE_MAX_AGE_SECONDS": "10",
        },
        {
            "FIREWALL_CONTROL_IP": "172.30.0.10",
            "FIREWALL_AGENT_CONTROL_IP": "172.30.0.2",
            "FIREWALL_CONTROL_INTERFACE": "eth0 bad",
        },
        {
            "FIREWALL_CONTROL_IP": "172.30.0.10",
            "FIREWALL_AGENT_CONTROL_IP": "172.30.0.2",
            "FIREWALL_LOOPBACK_FORWARD_SOURCE_IP": "not-an-ip",
        },
        {
            "FIREWALL_CONTROL_IP": "172.30.0.10",
            "FIREWALL_AGENT_CONTROL_IP": "172.30.0.2",
            "FIREWALL_LOOPBACK_FORWARD_SOURCE_IP": "127.0.0.1",
        },
        {
            "FIREWALL_CONTROL_IP": "172.30.0.10",
            "FIREWALL_AGENT_CONTROL_IP": "172.30.0.2",
            "FIREWALL_LOOPBACK_FORWARD_SOURCE_IP": "0.0.0.0",
        },
    ],
)
def test_firewall_config_rejects_invalid_fail_closed_values(env):
    with pytest.raises(FirewallConfigError):
        firewall_config_from_env(env)


def test_ipv4_ruleset_matches_spec_and_order():
    config = _base_config()
    rendered = render_ipv4_rules(config, "eth0", "eth1")
    lines = rendered.splitlines()
    assert lines[0] == "*filter"
    assert ":INPUT DROP [0:0]" in lines
    assert ":FORWARD DROP [0:0]" in lines
    assert ":OUTPUT DROP [0:0]" in lines
    assert ":WORKER-INPUT - [0:0]" in lines
    assert ":WORKER-OUTPUT - [0:0]" in lines
    assert ":WORKER-FORWARD - [0:0]" in lines
    assert "-A INPUT -j WORKER-INPUT" in lines
    assert "-A OUTPUT -j WORKER-OUTPUT" in lines
    assert "-A FORWARD -j WORKER-FORWARD" in lines
    assert lines[-1] == "COMMIT"

    rule_lines = [line for line in lines if line.startswith("-A ")]
    expected_chain_order = [
        "-A INPUT -j WORKER-INPUT",
        "-A OUTPUT -j WORKER-OUTPUT",
        "-A FORWARD -j WORKER-FORWARD",
        *_expected_input_rules(),
        *_expected_output_rules(),
        "-A WORKER-FORWARD -j DROP",
    ]
    assert rule_lines == expected_chain_order
    for cidr in SPEC_BLOCKED_CIDRS:
        assert any(
            line
            == f"-A WORKER-OUTPUT -d {cidr} -o eth1 -j REJECT --reject-with icmp-port-unreachable"
            for line in rule_lines
        )
    public_accept_index = rule_lines.index("-A WORKER-OUTPUT -o eth1 -j ACCEPT")
    for cidr in SPEC_BLOCKED_CIDRS:
        reject_index = rule_lines.index(
            f"-A WORKER-OUTPUT -d {cidr} -o eth1 -j REJECT --reject-with icmp-port-unreachable"
        )
        assert reject_index < public_accept_index


def test_ipv6_ruleset_drops_everything_except_loopback():
    rendered = render_ipv6_rules()
    lines = rendered.splitlines()
    assert lines[0] == "*filter"
    assert ":INPUT DROP [0:0]" in lines
    assert ":FORWARD DROP [0:0]" in lines
    assert ":OUTPUT DROP [0:0]" in lines
    assert "-A INPUT -i lo -j ACCEPT" in lines
    assert "-A OUTPUT -o lo -j ACCEPT" in lines
    assert not any(
        line.startswith("-A ") and "ACCEPT" in line and " lo " not in line
        for line in lines
    )


def test_ipv4_verifier_accepts_actual_kernel_rules_and_rejects_tampering():
    config = _base_config()
    actual = _canonical_kernel_rules()
    assert verify_ipv4_ruleset(actual, config, "eth0", "eth1")

    tampered_cases = [
        actual.replace("-P INPUT DROP", "-P INPUT ACCEPT", 1),
        actual.replace("-P OUTPUT DROP", "-P OUTPUT ACCEPT", 1),
        actual.replace("-P FORWARD DROP", "-P FORWARD ACCEPT", 1),
        actual.replace(
            "-A WORKER-OUTPUT -d 10.0.0.0/8 -o eth1 -j REJECT --reject-with icmp-port-unreachable\n",
            "",
        ),
        actual.replace(
            "-A WORKER-OUTPUT -d 169.254.0.0/16 -o eth1 -j REJECT --reject-with icmp-port-unreachable\n",
            "",
        ),
        actual.replace(
            "-A WORKER-OUTPUT -o eth0 -j REJECT --reject-with icmp-port-unreachable\n",
            "",
        ),
        actual.replace(
            "-A WORKER-OUTPUT -o eth1 -j ACCEPT\n",
            "-A WORKER-OUTPUT -o eth1 -j ACCEPT\n-A WORKER-OUTPUT -j ACCEPT\n",
        ),
        actual.replace(
            "-A WORKER-OUTPUT -d 10.0.0.0/8 -o eth1 -j REJECT --reject-with icmp-port-unreachable\n-A WORKER-OUTPUT -d 100.64.0.0/10 -o eth1 -j REJECT --reject-with icmp-port-unreachable\n",
            "-A WORKER-OUTPUT -d 100.64.0.0/10 -o eth1 -j REJECT --reject-with icmp-port-unreachable\n-A WORKER-OUTPUT -d 10.0.0.0/8 -o eth1 -j REJECT --reject-with icmp-port-unreachable\n",
        ),
        actual.replace(
            "-A WORKER-OUTPUT -o eth1 -j ACCEPT\n",
            "",
        ),
        actual.replace(
            "-A WORKER-INPUT -s 172.30.0.2/32 -i eth0 -p tcp -m tcp --dport 8787 -m conntrack --ctstate NEW -j ACCEPT\n",
            "",
        ),
        actual.replace(
            "-A WORKER-INPUT -s 172.30.0.2/32 -i eth0 -p tcp -m tcp --dport 8787 -m conntrack --ctstate NEW -j ACCEPT\n",
            "-A WORKER-INPUT -i eth0 -p tcp -m tcp --dport 8787 -m conntrack --ctstate NEW -j ACCEPT\n",
        ),
        actual.replace("-A INPUT -j WORKER-INPUT\n", "", 1),
        actual.replace("-N WORKER-FORWARD\n", "", 1).replace(
            "-A FORWARD -j WORKER-FORWARD\n", "", 1
        ).replace("-A WORKER-FORWARD -j DROP\n", ""),
    ]
    for idx, tampered in enumerate(tampered_cases):
        assert tampered != actual, f"tamper case {idx} did not change output"
        assert not verify_ipv4_ruleset(tampered, config, "eth0", "eth1"), idx


def test_ipv6_verifier_accepts_only_drop_except_loopback():
    good = "\n".join(
        [
            "-P INPUT DROP",
            "-P FORWARD DROP",
            "-P OUTPUT DROP",
            "-A INPUT -i lo -j ACCEPT",
            "-A OUTPUT -o lo -j ACCEPT",
        ]
    ) + "\n"
    assert verify_ipv6_ruleset(good)
    for bad in [
        good.replace("-P OUTPUT DROP", "-P OUTPUT ACCEPT"),
        good.replace("-P INPUT DROP", "-P INPUT ACCEPT"),
        good.replace("-A INPUT -i lo -j ACCEPT\n", "-A INPUT -i lo -j ACCEPT\n-A INPUT -j ACCEPT\n"),
        good.replace("-A OUTPUT -o lo -j ACCEPT\n", ""),
        good.replace("-A INPUT -i lo -j ACCEPT\n", ""),
        good.replace("-A INPUT -i lo -j ACCEPT", "-A INPUT -i eth0 -j ACCEPT"),
    ]:
        assert not verify_ipv6_ruleset(bad)


def test_dev_loopback_forward_rule_is_explicit_and_verified_only_when_configured():
    prod_config = _base_config()
    dev_config = _base_config(loopback_forward_source_ip="172.31.0.1")
    dev_rule = (
        "-A WORKER-INPUT -s 172.31.0.1/32 -i eth1 -p tcp -m tcp "
        "--dport 8787 -m conntrack --ctstate NEW -j ACCEPT"
    )

    prod_rendered = render_ipv4_rules(prod_config, "eth0", "eth1").splitlines()
    assert not any(dev_rule in line for line in prod_rendered)

    dev_rendered = render_ipv4_rules(dev_config, "eth0", "eth1").splitlines()
    assert dev_rule in dev_rendered
    input_lines = [line for line in dev_rendered if line.startswith("-A WORKER-INPUT ")]
    assert input_lines == [
        *[
            line
            for line in _expected_input_rules()
            if not line.endswith("-j DROP")
        ],
        dev_rule,
        "-A WORKER-INPUT -j DROP",
    ]

    default_actual = _canonical_kernel_rules()
    dev_actual = default_actual.replace(
        "-A WORKER-INPUT -j DROP\n",
        dev_rule + "\n-A WORKER-INPUT -j DROP\n",
        1,
    )
    assert dev_actual != default_actual
    assert verify_ipv4_ruleset(dev_actual, dev_config, "eth0", "eth1")
    assert not verify_ipv4_ruleset(dev_actual, prod_config, "eth0", "eth1")
    assert not verify_ipv4_ruleset(
        default_actual, dev_config, "eth0", "eth1"
    )
    for tampered in (
        dev_actual.replace(dev_rule + "\n", ""),
        dev_actual.replace("172.31.0.1/32", "172.31.0.2/32"),
        dev_actual.replace("-i eth1 -p tcp -m tcp --dport 8787", "-i eth0 -p tcp -m tcp --dport 8787"),
    ):
        assert not verify_ipv4_ruleset(tampered, dev_config, "eth0", "eth1")
