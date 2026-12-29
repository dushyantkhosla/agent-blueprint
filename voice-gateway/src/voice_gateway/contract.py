"""Runtime Voice contract for the speech gateway.

Loads and validates ``contracts/voice-contract.json`` (the single source of
truth shared with the SvelteKit app) and publishes typed constants and sets so
gateway modules never re-declare protocol numbers or wire frame names.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

# Repo dev/tests: <root>/voice-gateway/src/voice_gateway/contract.py
_REPO_CONTRACT = Path(__file__).resolve().parents[3] / "contracts" / "voice-contract.json"
# Container images bake the artifact at /contracts/voice-contract.json.
_CONTAINER_CONTRACT = Path("/contracts/voice-contract.json")
_ENV_VAR = "VOICE_CONTRACT_PATH"


class VoiceContractError(RuntimeError):
    """Raised when the shared Voice contract artifact is missing or malformed."""


def _require_mapping(value: Any, key: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise VoiceContractError(f"{key} must be an object")
    return value


def _require_string(value: Any, key: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise VoiceContractError(f"{key} must be a non-empty string")
    return value


def _require_positive_int(value: Any, key: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise VoiceContractError(f"{key} must be a positive integer")
    return value


def _require_string_list(value: Any, key: str) -> list[str]:
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(item, str) and item for item in value)
    ):
        raise VoiceContractError(f"{key} must be a non-empty list of strings")
    if len(set(value)) != len(value):
        raise VoiceContractError(f"{key} contains duplicates")
    return value


def resolve_contract_path(explicit: str | os.PathLike[str] | None = None) -> Path:
    """Resolve the contract artifact path (env override, repo dev, container)."""
    override = explicit if explicit is not None else os.environ.get(_ENV_VAR)
    if override:
        path = Path(override).expanduser()
        if not path.is_file():
            raise VoiceContractError(f"{_ENV_VAR} points to a missing contract file: {path}")
        return path.resolve()
    for candidate in (_REPO_CONTRACT, _CONTAINER_CONTRACT):
        if candidate.is_file():
            return candidate
    raise VoiceContractError(
        "Voice contract artifact contracts/voice-contract.json not found; "
        f"looked in {_REPO_CONTRACT} and {_CONTAINER_CONTRACT} "
        f"(override with {_ENV_VAR})"
    )


def validate_contract(raw: Any) -> dict[str, Any]:
    """Validate required keys, types and internal consistency of the artifact."""
    root = _require_mapping(raw, "root")

    cookie = _require_mapping(root.get("session_cookie"), "session_cookie")
    _require_string(cookie.get("name"), "session_cookie.name")
    _require_string(cookie.get("derivation_suffix"), "session_cookie.derivation_suffix")
    vectors = cookie.get("golden_vectors")
    if not isinstance(vectors, list) or len(vectors) < 2:
        raise VoiceContractError("session_cookie.golden_vectors must contain at least two vectors")
    for index, vector in enumerate(vectors):
        entry = _require_mapping(vector, f"session_cookie.golden_vectors[{index}]")
        _require_string(entry.get("token"), f"session_cookie.golden_vectors[{index}].token")
        digest = _require_string(entry.get("digest"), f"session_cookie.golden_vectors[{index}].digest")
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise VoiceContractError(
                f"session_cookie.golden_vectors[{index}].digest must be a sha256 hex digest"
            )

    _require_positive_int(root.get("message_max_chars"), "message_max_chars")
    _require_string(root.get("voice_detail_marker"), "voice_detail_marker")
    _require_string(root.get("voice_continuation_entry_kind"), "voice_continuation_entry_kind")

    _require_string_list(root.get("audio_start_kinds"), "audio_start_kinds")

    audio = _require_mapping(root.get("audio"), "audio")
    input_rate = _require_positive_int(audio.get("input_sample_rate"), "audio.input_sample_rate")
    _require_positive_int(audio.get("output_sample_rate"), "audio.output_sample_rate")
    frame_samples = _require_positive_int(audio.get("frame_samples"), "audio.frame_samples")
    frame_bytes = _require_positive_int(audio.get("frame_bytes"), "audio.frame_bytes")
    frame_ms = _require_positive_int(audio.get("frame_duration_ms"), "audio.frame_duration_ms")
    if frame_bytes != frame_samples * 2:
        raise VoiceContractError("audio.frame_bytes must be audio.frame_samples * 2")
    if frame_ms != round(frame_samples * 1000 / input_rate):
        raise VoiceContractError(
            "audio.frame_duration_ms must match audio.frame_samples at audio.input_sample_rate"
        )

    wire = _require_mapping(root.get("wire_frames"), "wire_frames")
    _require_string_list(wire.get("client_to_gateway"), "wire_frames.client_to_gateway")
    _require_string_list(wire.get("gateway_to_client"), "wire_frames.gateway_to_client")

    return root


def load_contract(path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Load and validate the Voice contract from disk."""
    resolved = resolve_contract_path(path)
    try:
        raw = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise VoiceContractError(f"Could not load Voice contract from {resolved}: {exc}") from exc
    return validate_contract(raw)


CONTRACT_PATH: Path = resolve_contract_path()
CONTRACT: dict[str, Any] = load_contract(CONTRACT_PATH)

SESSION_COOKIE_NAME: str = CONTRACT["session_cookie"]["name"]
SESSION_COOKIE_SUFFIX: str = CONTRACT["session_cookie"]["derivation_suffix"]
SESSION_COOKIE_GOLDEN_VECTORS: tuple[dict[str, str], ...] = tuple(
    CONTRACT["session_cookie"]["golden_vectors"]
)

MESSAGE_MAX_CHARS: int = CONTRACT["message_max_chars"]
VOICE_DETAIL_MARKER: str = CONTRACT["voice_detail_marker"]
VOICE_CONTINUATION_ENTRY_KIND: str = CONTRACT["voice_continuation_entry_kind"]

AUDIO_START_KINDS: tuple[str, ...] = tuple(CONTRACT["audio_start_kinds"])
AUDIO_START_KIND_SET: frozenset[str] = frozenset(AUDIO_START_KINDS)

INPUT_SAMPLE_RATE: int = CONTRACT["audio"]["input_sample_rate"]
OUTPUT_SAMPLE_RATE: int = CONTRACT["audio"]["output_sample_rate"]
FRAME_SAMPLES: int = CONTRACT["audio"]["frame_samples"]
FRAME_BYTES: int = CONTRACT["audio"]["frame_bytes"]
FRAME_DURATION_MS: int = CONTRACT["audio"]["frame_duration_ms"]

CLIENT_FRAME_TYPES: frozenset[str] = frozenset(CONTRACT["wire_frames"]["client_to_gateway"])
GATEWAY_FRAME_TYPES: frozenset[str] = frozenset(CONTRACT["wire_frames"]["gateway_to_client"])

# Typed wire frame name maps derived from the JSON, for use in frame payloads.
CLIENT_FRAME: Mapping[str, str] = MappingProxyType({name: name for name in CLIENT_FRAME_TYPES})
GATEWAY_FRAME: Mapping[str, str] = MappingProxyType({name: name for name in GATEWAY_FRAME_TYPES})


def is_client_frame_type(value: Any) -> bool:
    return isinstance(value, str) and value in CLIENT_FRAME_TYPES


def is_gateway_frame_type(value: Any) -> bool:
    return isinstance(value, str) and value in GATEWAY_FRAME_TYPES


def is_audio_start_kind(value: Any) -> bool:
    return isinstance(value, str) and value in AUDIO_START_KIND_SET
