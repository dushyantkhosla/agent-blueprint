from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check-worker-env.sh"


def _run(tmp_path: Path, env_text: str) -> subprocess.CompletedProcess[str]:
    env_file = tmp_path / ".env"
    env_file.write_text(env_text)
    return subprocess.run(
        ["bash", str(SCRIPT), str(env_file)],
        capture_output=True,
        text=True,
        timeout=10,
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
