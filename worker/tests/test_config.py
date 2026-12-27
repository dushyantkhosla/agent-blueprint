from __future__ import annotations

from pathlib import Path

import pytest

from skill_worker.config import (
    ConfigError,
    WorkerConfig,
    config_from_env,
    parse_credentials_json,
    runner_config_from_env,
)


def test_config_defaults_match_worker_contract():
    config = config_from_env({"WORKER_AUTH_TOKEN": "worker-token"})

    assert isinstance(config, WorkerConfig)
    assert config.auth_token == "worker-token"
    assert config.workspace_root == Path("/workspace")
    assert config.home_dir == Path("/home/worker")
    assert config.default_timeout_seconds == 300.0
    assert config.max_timeout_seconds == 3600.0
    assert config.max_concurrency == 1
    assert config.queue_timeout_seconds == 5.0
    assert config.max_output_bytes == 16 * 1024 * 1024
    assert config.response_send_timeout_seconds == 30.0
    assert config.heartbeat_seconds == 10.0
    assert config.terminate_grace_seconds == 2.0
    assert config.cleanup_verify_timeout_seconds == 5.0
    assert config.test_fail_cleanup_verification is False
    assert config.host == "0.0.0.0"
    assert config.port == 8787
    assert config.tz == "UTC"


def test_config_reads_environment_overrides():
    config = config_from_env(
        {
            "WORKER_AUTH_TOKEN": "worker-token",
            "WORKER_WORKSPACE_ROOT": "/srv/workspace",
            "WORKER_HOME_DIR": "/srv/home",
            "WORKER_DEFAULT_TIMEOUT_SECONDS": "12.5",
            "WORKER_MAX_TIMEOUT_SECONDS": "60",
            "WORKER_MAX_CONCURRENCY": "3",
            "WORKER_QUEUE_TIMEOUT_SECONDS": "0",
            "WORKER_MAX_OUTPUT_BYTES": "4096",
            "WORKER_RESPONSE_SEND_TIMEOUT_SECONDS": "12.5",
            "WORKER_HEARTBEAT_SECONDS": "1.5",
            "WORKER_TERMINATE_GRACE_SECONDS": "0.5",
            "WORKER_CLEANUP_VERIFY_TIMEOUT_SECONDS": "1.25",
            "WORKER_HOST": "127.0.0.1",
            "WORKER_PORT": "9000",
            "WORKER_TZ": "Europe/London",
        }
    )

    assert config.workspace_root == Path("/srv/workspace")
    assert config.home_dir == Path("/srv/home")
    assert config.default_timeout_seconds == 12.5
    assert config.max_timeout_seconds == 60.0
    assert config.max_concurrency == 3
    assert config.queue_timeout_seconds == 0.0
    assert config.max_output_bytes == 4096
    assert config.response_send_timeout_seconds == 12.5
    assert config.heartbeat_seconds == 1.5
    assert config.terminate_grace_seconds == 0.5
    assert config.cleanup_verify_timeout_seconds == 1.25
    assert config.host == "127.0.0.1"
    assert config.port == 9000
    assert config.tz == "Europe/London"


@pytest.mark.parametrize("env", [{}, {"WORKER_AUTH_TOKEN": ""}, {"WORKER_AUTH_TOKEN": "  "}])
def test_config_requires_non_empty_worker_token(env):
    with pytest.raises(ConfigError, match="WORKER_AUTH_TOKEN"):
        config_from_env(env)


def test_config_rejects_worker_token_equal_to_pwa_token():
    with pytest.raises(ConfigError, match="distinct"):
        config_from_env(
            {"WORKER_AUTH_TOKEN": "same-token", "PWA_AUTH_TOKEN": "same-token"}
        )


@pytest.mark.parametrize(
    "overrides",
    [
        {"WORKER_DEFAULT_TIMEOUT_SECONDS": "not-a-number"},
        {"WORKER_DEFAULT_TIMEOUT_SECONDS": "0"},
        {"WORKER_DEFAULT_TIMEOUT_SECONDS": "100", "WORKER_MAX_TIMEOUT_SECONDS": "10"},
        {"WORKER_MAX_CONCURRENCY": "0"},
        {"WORKER_MAX_OUTPUT_BYTES": "0"},
        {"WORKER_RESPONSE_SEND_TIMEOUT_SECONDS": "0"},
        {"WORKER_RESPONSE_SEND_TIMEOUT_SECONDS": "-1"},
        {"WORKER_RESPONSE_SEND_TIMEOUT_SECONDS": "nan"},
        {"WORKER_HEARTBEAT_SECONDS": "-1"},
        {"WORKER_CLEANUP_VERIFY_TIMEOUT_SECONDS": "0"},
        {"WORKER_PORT": "70000"},
        {"WORKER_MAX_TIMEOUT_SECONDS": "nan"},
    ],
)
def test_config_rejects_invalid_values(overrides):
    env = {"WORKER_AUTH_TOKEN": "worker-token", **overrides}
    with pytest.raises(ConfigError):
        config_from_env(env)


def test_credentials_parse_valid_json_object():
    assert parse_credentials_json(None) == {}
    assert parse_credentials_json(
        '{"OPENROUTER_API_KEY":"worker-key","CUSTOM_TOKEN":"value"}'
    ) == {"OPENROUTER_API_KEY": "worker-key", "CUSTOM_TOKEN": "value"}


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "not-json",
        "[]",
        '"string"',
        "null",
        '{"BRAVO":"x"} trailing',
        '{"NUMBER":1}',
        '{"BOOL":true}',
        '{"NULL":null}',
        '{"OBJECT":{}}',
        '{"ARRAY":[]}',
        '{"HAS\\u0000NUL":"value"}',
        '{"VALUE_NUL":"a\\u0000b"}',
        '{"1INVALID":"value"}',
        '{"HAS-DASH":"value"}',
        '{"":"value"}',
        '{"PATH":"/tmp"}',
        '{"HOME":"/tmp"}',
        '{"TMPDIR":"/tmp"}',
        '{"BASH_ENV":"/tmp/hook"}',
        '{"ENV":"/tmp/hook"}',
        '{"LD_PRELOAD":"/tmp/lib.so"}',
        '{"WORKER_AUTH_TOKEN":"same-token"}',
        '{"WORKER_DEV_AUTH_TOKEN":"same-token"}',
        '{"WORKER_CREDENTIALS":"{}"}',
        '{"PWA_AUTH_TOKEN":"same-token"}',
        '{"PI_DURABLE_TOKEN":"same-token"}',
        '{"WORKER_IPC_FD":"3"}',
        '{"WORKER_SOMETHING":"value"}',
        '{"PWA_SOMETHING":"value"}',
    ],
)
def test_credentials_reject_invalid_or_reserved_configuration(raw):
    with pytest.raises(ConfigError):
        parse_credentials_json(raw)


def test_control_config_validates_worker_credentials_when_present():
    config = config_from_env(
        {
            "WORKER_AUTH_TOKEN": "worker-token",
            "WORKER_CREDENTIALS": '{"OPENROUTER_API_KEY":"worker-key"}',
        }
    )
    assert config.auth_token == "worker-token"
    with pytest.raises(ConfigError):
        config_from_env(
            {
                "WORKER_AUTH_TOKEN": "worker-token",
                "WORKER_CREDENTIALS": '{"PATH":"/tmp"}',
            }
        )


def test_runner_config_reads_credentials_and_rejects_invalid_fail_closed():
    config = runner_config_from_env(
        {
            "WORKER_WORKSPACE_ROOT": "/srv/workspace",
            "WORKER_HOME_DIR": "/srv/home",
            "WORKER_CREDENTIALS": '{"OPENROUTER_API_KEY":"worker-key"}',
            "WORKER_CLEANUP_VERIFY_TIMEOUT_SECONDS": "1.5",
            "WORKER_IPC_FD": "7",
        }
    )
    assert config.workspace_root == Path("/srv/workspace")
    assert config.home_dir == Path("/srv/home")
    assert config.credentials == {"OPENROUTER_API_KEY": "worker-key"}
    assert config.redaction_secrets == ("worker-key",)
    assert config.cleanup_verify_timeout_seconds == 1.5
    assert config.test_fail_cleanup_verification is False
    assert config.ipc_fd == 7

    with pytest.raises(ConfigError):
        runner_config_from_env({"WORKER_CREDENTIALS": "{broken"})
