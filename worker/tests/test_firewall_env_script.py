from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check-worker-env.sh"
TOKEN_ENV_KEYS = ("PWA_AUTH_TOKEN", "WORKER_AUTH_TOKEN", "WORKER_DEV_AUTH_TOKEN")


def _run(
    tmp_path: Path,
    env_text: str,
    env_overrides: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env_file = tmp_path / ".env"
    env_file.write_text(env_text)
    env = {key: value for key, value in os.environ.items() if key not in TOKEN_ENV_KEYS}
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        ["bash", str(SCRIPT), str(env_file)],
        capture_output=True,
        text=True,
        timeout=10,
        env=env,
    )


def test_valid_root_env_accepts_distinct_non_empty_worker_token(tmp_path):
    result = _run(
        tmp_path,
        "PWA_AUTH_TOKEN=pwa-secret-value\n"
        "WORKER_AUTH_TOKEN=worker-secret-value\n",
    )
    assert result.returncode == 0
    assert "pwa-secret-value" not in result.stdout + result.stderr
    assert "worker-secret-value" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    "env_text,expected_word",
    [
        ("PWA_AUTH_TOKEN=pwa-secret-value\n", "WORKER_AUTH_TOKEN"),
        (
            "PWA_AUTH_TOKEN=pwa-secret-value\nWORKER_AUTH_TOKEN=\n",
            "WORKER_AUTH_TOKEN",
        ),
        (
            "PWA_AUTH_TOKEN=pwa-secret-value\nWORKER_AUTH_TOKEN=   \n",
            "WORKER_AUTH_TOKEN",
        ),
        (
            "PWA_AUTH_TOKEN=shared-secret-value\n"
            "WORKER_AUTH_TOKEN=shared-secret-value\n",
            "distinct",
        ),
    ],
)
def test_missing_empty_or_shared_worker_token_fails_closed_without_secret_values(
    tmp_path, env_text, expected_word
):
    result = _run(tmp_path, env_text)
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert expected_word in combined
    assert "pwa-secret-value" not in combined
    assert "shared-secret-value" not in combined
    assert "worker-secret-value" not in combined


@pytest.mark.parametrize(
    "pwa_line,worker_line",
    [
        ('PWA_AUTH_TOKEN="shared-secret-value"', "WORKER_AUTH_TOKEN=shared-secret-value"),
        ("PWA_AUTH_TOKEN='shared-secret-value'", 'WORKER_AUTH_TOKEN="shared-secret-value"'),
        ('PWA_AUTH_TOKEN="shared-secret-value"', "WORKER_AUTH_TOKEN='shared-secret-value'"),
        ("PWA_AUTH_TOKEN='padded-secret   '", 'WORKER_AUTH_TOKEN="padded-secret   "'),
    ],
)
def test_quoted_dotenv_tokens_are_compared_by_effective_value(
    tmp_path, pwa_line, worker_line
):
    result = _run(tmp_path, f"{pwa_line}\n{worker_line}\n")
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert "distinct" in combined
    for secret in ("shared-secret-value", "padded-secret"):
        assert secret not in combined


def test_unquoting_keeps_distinct_tokens_distinct_and_ignores_comments(tmp_path):
    result = _run(
        tmp_path,
        'PWA_AUTH_TOKEN="pwa secret" # login token\n'
        "WORKER_AUTH_TOKEN='worker-secret' # worker token\n",
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "env_overrides",
    [
        {"WORKER_AUTH_TOKEN": "pwa-secret-value"},
        {"PWA_AUTH_TOKEN": "worker-secret-value"},
    ],
)
def test_shell_environment_takes_precedence_over_dotenv_tokens(
    tmp_path, env_overrides
):
    result = _run(
        tmp_path,
        "PWA_AUTH_TOKEN=pwa-secret-value\n"
        "WORKER_AUTH_TOKEN=worker-secret-value\n",
        env_overrides,
    )
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert "distinct" in combined
    for secret in ("pwa-secret-value", "worker-secret-value"):
        assert secret not in combined


def test_empty_shell_environment_token_fails_even_when_dotenv_sets_one(tmp_path):
    result = _run(
        tmp_path,
        "PWA_AUTH_TOKEN=pwa-secret-value\n"
        "WORKER_AUTH_TOKEN=worker-secret-value\n",
        {"WORKER_AUTH_TOKEN": ""},
    )
    assert result.returncode != 0
    assert "WORKER_AUTH_TOKEN" in result.stdout + result.stderr
    assert "worker-secret-value" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    "env_text",
    [
        'PWA_AUTH_TOKEN=interpolated-secret\nWORKER_AUTH_TOKEN="${PWA_AUTH_TOKEN}"\n',
        'PWA_AUTH_TOKEN=interpolated-secret\nWORKER_AUTH_TOKEN=$PWA_AUTH_TOKEN\n',
        'PWA_AUTH_TOKEN=interpolated-secret\nWORKER_AUTH_TOKEN=${MISSING:-interpolated-secret}\n',
        'PWA_AUTH_TOKEN="multi\nline-secret"\nWORKER_AUTH_TOKEN=\'multi\nline-secret\'\n',
        'PWA_AUTH_TOKEN=  padded-secret  \nWORKER_AUTH_TOKEN=padded-secret\n',
    ],
)
def test_interpolated_multiline_and_whitespace_tokens_compare_by_compose_value(
    tmp_path, env_text
):
    result = _run(tmp_path, env_text)
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert "distinct" in combined
    for secret in (
        "interpolated-secret",
        "line-secret",
        "padded-secret",
    ):
        assert secret not in combined


def test_shell_environment_interpolation_precedence_matches_compose(tmp_path):
    env_text = (
        "PWA_AUTH_TOKEN=file-pwa-value\n"
        "WORKER_AUTH_TOKEN=${PWA_AUTH_TOKEN}\n"
    )
    # A shell PWA token changes what the .env reference expands to, so both
    # effective tokens are the shell value (not the file's value).
    bad = _run(tmp_path, env_text, {"PWA_AUTH_TOKEN": "shell-pwa-value"})
    assert bad.returncode != 0
    combined = bad.stdout + bad.stderr
    assert "distinct" in combined
    assert "shell-pwa-value" not in combined
    assert "file-pwa-value" not in combined

    # A shell worker token still overrides the .env interpolation result.
    ok = _run(tmp_path, env_text, {"WORKER_AUTH_TOKEN": "shell-worker-value"})
    assert ok.returncode == 0, ok.stderr
    assert "shell-worker-value" not in ok.stdout + ok.stderr
    assert "file-pwa-value" not in ok.stdout + ok.stderr


@pytest.mark.parametrize(
    "env_text",
    [
        'PWA_AUTH_TOKEN=parse-error-secret\nWORKER_AUTH_TOKEN="${PWA_AUTH_TOKEN"\n',
        'PWA_AUTH_TOKEN=parse-error-secret\nWORKER_AUTH_TOKEN="unterminated\n',
        'PWA_AUTH_TOKEN=parse-error-secret\nWORKER_AUTH_TOKEN=${MISSING:?parse-error-secret}\n',
    ],
)
def test_unsupported_or_malformed_dotenv_fails_closed_without_secrets(
    tmp_path, env_text
):
    result = _run(tmp_path, env_text)
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert "parse-error-secret" not in combined


def test_compose_valid_key_names_are_parsed(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "PWA_AUTH_TOKEN=key-name-secret\n"
        "WORKER_AUTH_TOKEN=other-token\n"
        "DASH-KEY=hyphen-value\n"
        "DOT.KEY=dot-value\n"
        "1DIGIT=digit-value\n"
        "-LEADING=leading-value\n"
    )
    lib = Path(__file__).resolve().parents[2] / "scripts" / "worker-env-lib.sh"
    for key, expected in (
        ("DASH-KEY", "hyphen-value"),
        ("DOT.KEY", "dot-value"),
        ("1DIGIT", "digit-value"),
        ("-LEADING", "leading-value"),
    ):
        result = subprocess.run(
            [
                "bash",
                "-c",
                f'source "{lib}"; env_value "$1" "$2"',
                "_",
                key,
                str(env_file),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == expected
    # The preflight still compares effective token values without leaking.
    check = _run(
        tmp_path,
        "PWA_AUTH_TOKEN=key-name-secret\nWORKER_AUTH_TOKEN=other-token\nDASH-KEY=x\n",
    )
    assert check.returncode == 0, check.stderr


def test_malformed_text_after_quoted_value_fails_closed_without_secret(tmp_path):
    result = _run(
        tmp_path,
        "PWA_AUTH_TOKEN=malformed-quote-secret\n"
        'WORKER_AUTH_TOKEN="malformed-quote-secret"junk\n',
    )
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert "malformed-quote-secret" not in combined

    inline_comment = _run(
        tmp_path,
        'PWA_AUTH_TOKEN="pwa-secret" # comment\n'
        "WORKER_AUTH_TOKEN='other-secret' # comment\n",
    )
    assert inline_comment.returncode == 0, inline_comment.stderr
