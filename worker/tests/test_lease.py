from __future__ import annotations

import json
import os
import time

import pytest

from skill_worker.config import ConfigError, config_from_env
from skill_worker.lease import check_lease, clear_lease, write_lease


def test_lease_write_and_check_are_atomic_fresh_and_secret_free(tmp_path):
    lease = tmp_path / "state" / "lease.json"
    lease.parent.mkdir()
    write_lease(lease, sequence=7, now=1000.0)

    content = lease.read_text()
    payload = json.loads(content)
    assert payload == {
        "version": 1,
        "timestamp": 1000.0,
        "sequence": 7,
    }
    assert oct(lease.stat().st_mode & 0o777) == "0o644"
    assert check_lease(lease, max_age_seconds=10.0, now=1001.5).fresh
    # Refresh replaces the file and increments the caller-visible sequence.
    write_lease(lease, sequence=8, now=1002.0)
    assert json.loads(lease.read_text())["sequence"] == 8
    assert not list(lease.parent.glob("*.tmp.*"))


def test_missing_stale_future_and_malformed_leases_are_rejected(tmp_path):
    lease = tmp_path / "lease.json"
    assert not check_lease(lease, max_age_seconds=5.0, now=100.0).fresh

    write_lease(lease, sequence=1, now=100.0)
    assert not check_lease(lease, max_age_seconds=5.0, now=105.01).fresh
    assert not check_lease(lease, max_age_seconds=5.0, now=98.0).fresh

    clear_lease(lease)
    assert not check_lease(lease, max_age_seconds=5.0, now=100.0).fresh

    bad_payloads = [
        b"",
        b"{",
        b"[]",
        b"\xff\xfe",
        json.dumps(
            {"version": 2, "timestamp": 100.0, "sequence": 1}
        ).encode(),
        json.dumps(
            {"version": 1, "timestamp": "100", "sequence": 1}
        ).encode(),
        json.dumps(
            {"version": 1, "timestamp": True, "sequence": 1}
        ).encode(),
        json.dumps(
            {"version": 1, "timestamp": 100.0, "sequence": -1}
        ).encode(),
        json.dumps(
            {"version": 1, "timestamp": 100.0, "sequence": True}
        ).encode(),
        b'{"version":1,"timestamp":100.0,"sequence":1,"pad":"' + b"x" * 5000 + b'"}',
    ]
    for raw in bad_payloads:
        lease.write_bytes(raw)
        assert not check_lease(lease, max_age_seconds=5.0, now=100.0).fresh


def test_lease_symlink_is_rejected(tmp_path):
    target = tmp_path / "real.json"
    write_lease(target, sequence=1, now=100.0)
    link = tmp_path / "link.json"
    link.symlink_to(target)

    assert not check_lease(link, max_age_seconds=5.0, now=100.0).fresh


def test_lease_is_written_with_current_time_when_unspecified(tmp_path):
    lease = tmp_path / "lease.json"
    write_lease(lease, sequence=1)
    timestamp = json.loads(lease.read_text())["timestamp"]
    assert abs(time.time() - timestamp) < 5.0
    assert check_lease(lease, max_age_seconds=5.0).fresh


def test_worker_config_lease_defaults_and_overrides():
    config = config_from_env({"WORKER_AUTH_TOKEN": "worker-token"})
    assert config.firewall_lease_path is not None
    assert os.fspath(config.firewall_lease_path) == "/run/worker-firewall/lease.json"
    assert config.firewall_lease_max_age_seconds == 10.0
    assert config.firewall_lease_check_interval_seconds == 1.0
    assert config.firewall_startup_timeout_seconds == 30.0

    configured = config_from_env(
        {
            "WORKER_AUTH_TOKEN": "worker-token",
            "WORKER_FIREWALL_LEASE_PATH": "/tmp/custom-lease.json",
            "WORKER_FIREWALL_LEASE_MAX_AGE_SECONDS": "4.5",
            "WORKER_FIREWALL_LEASE_CHECK_INTERVAL_SECONDS": "0.25",
            "WORKER_FIREWALL_STARTUP_TIMEOUT_SECONDS": "2.5",
        }
    )
    assert os.fspath(configured.firewall_lease_path) == "/tmp/custom-lease.json"
    assert configured.firewall_lease_max_age_seconds == 4.5
    assert configured.firewall_lease_check_interval_seconds == 0.25
    assert configured.firewall_startup_timeout_seconds == 2.5


@pytest.mark.parametrize(
    "overrides",
    [
        {"WORKER_FIREWALL_LEASE_PATH": ""},
        {"WORKER_FIREWALL_LEASE_PATH": "   "},
        {"WORKER_FIREWALL_LEASE_MAX_AGE_SECONDS": "0"},
        {"WORKER_FIREWALL_LEASE_MAX_AGE_SECONDS": "nan"},
        {"WORKER_FIREWALL_LEASE_CHECK_INTERVAL_SECONDS": "-1"},
        {"WORKER_FIREWALL_STARTUP_TIMEOUT_SECONDS": "0"},
    ],
)
def test_worker_config_rejects_invalid_lease_settings(overrides):
    with pytest.raises(ConfigError):
        config_from_env({"WORKER_AUTH_TOKEN": "worker-token", **overrides})
