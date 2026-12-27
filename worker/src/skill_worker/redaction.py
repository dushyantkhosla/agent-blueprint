from __future__ import annotations

from typing import Iterable

REDACTED = "[REDACTED]"


class StreamRedactor:
    """Exact-substring best-effort redaction across arbitrary chunk boundaries.

    The redactor holds back only the longest suffix of buffered text that is a
    proper prefix of a known secret, so secrets split across chunks are still
    matched without delaying unrelated output. It intentionally does not catch
    transformed, encoded, split-by-character, written-to-file, or
    network-exfiltrated values; redaction is not a security boundary.
    """

    def __init__(self, secrets: Iterable[str]) -> None:
        self._secrets = tuple(
            sorted({secret for secret in secrets if secret}, key=len, reverse=True)
        )
        self._buffer = ""

    def _earliest_match(self, text: str, start: int = 0) -> tuple[int, str] | None:
        best_index = -1
        best_secret = ""
        for secret in self._secrets:
            index = text.find(secret, start)
            if index == -1:
                continue
            if (
                best_index == -1
                or index < best_index
                or (index == best_index and len(secret) > len(best_secret))
            ):
                best_index = index
                best_secret = secret
        if best_index == -1:
            return None
        return best_index, best_secret

    def _held_suffix_length(self, text: str) -> int:
        best = 0
        for secret in self._secrets:
            upper = min(len(secret) - 1, len(text))
            for length in range(upper, best, -1):
                if text.endswith(secret[:length]):
                    best = length
                    break
        return best

    def feed(self, text: str) -> str:
        if not text:
            return ""
        if not self._secrets:
            return text
        self._buffer += text
        pieces: list[str] = []
        while True:
            match = self._earliest_match(self._buffer)
            if match is None:
                break
            index, secret = match
            end = index + len(secret)
            if end == len(self._buffer) and any(
                other != secret and other.startswith(secret)
                for other in self._secrets
            ):
                break
            pieces.append(self._buffer[:index])
            pieces.append(REDACTED)
            self._buffer = self._buffer[end:]
        held = self._held_suffix_length(self._buffer)
        emit_length = len(self._buffer) - held
        if emit_length > 0:
            pieces.append(self._buffer[:emit_length])
            self._buffer = self._buffer[emit_length:]
        return "".join(pieces)

    def flush(self) -> str:
        remaining = self._buffer
        self._buffer = ""
        if not remaining:
            return ""
        if not self._secrets:
            return remaining
        pieces: list[str] = []
        position = 0
        while position < len(remaining):
            match = self._earliest_match(remaining, position)
            if match is None:
                pieces.append(remaining[position:])
                break
            index, secret = match
            pieces.append(remaining[position:index])
            pieces.append(REDACTED)
            position = index + len(secret)
        return "".join(pieces)


def redact_text(text: str, secrets: Iterable[str]) -> str:
    redactor = StreamRedactor(secrets)
    return redactor.feed(text) + redactor.flush()
