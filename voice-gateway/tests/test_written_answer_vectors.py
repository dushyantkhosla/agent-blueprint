"""Gateway side of the shared Written answer parity vectors.

contracts/written-answer-vectors.json holds raw inputs and expected
marker/fence/section outcomes consumed by both
app/tests/written-answer.test.ts and this test. The gateway owns the canonical
sentence map; this asserts its stream and replay agree with the vectors that
drive the browser parser.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from voice_gateway.spoken_reply import (
    VOICE_DETAIL_MARKER,
    SpokenReplyStream,
    segment_written_answer,
)

VECTORS: dict[str, Any] = json.loads(
    (Path(__file__).resolve().parents[2] / "contracts" / "written-answer-vectors.json").read_text()
)


@pytest.mark.parametrize("vector", VECTORS["vectors"], ids=lambda v: v["name"])
def test_written_answer_vector_matches_gateway_sentence_map(vector: dict[str, Any]) -> None:
    raw = vector["raw"].replace("{marker}", VOICE_DETAIL_MARKER)
    stream = SpokenReplyStream()
    stream.feed(raw)
    stream.flush()

    expected = vector["gateway"]
    assert stream.marker_seen == expected["marker_seen"]
    assert stream.marker_seen == vector["hasMarker"]
    assert [s.text for s in stream.sentences if s.section == "gist"] == expected["spoken"]
    assert [s.text for s in stream.sentences if s.section == "detail"] == expected["detail_sentences"]
    assert all(VOICE_DETAIL_MARKER not in s.text for s in stream.sentences)
    assert all(
        VOICE_DETAIL_MARKER not in raw[s.raw_start : s.raw_end] for s in stream.sentences
    )

    replay = segment_written_answer(raw)
    assert [(s.id, s.section, s.text, s.raw_start, s.raw_end) for s in replay] == [
        (s.id, s.section, s.text, s.raw_start, s.raw_end) for s in stream.sentences
    ]

    offset = stream.detail_continuation_offset
    continuation = expected["detail_continuation"]
    if continuation is None:
        assert offset is None
    else:
        assert offset is not None
        assert raw[offset:].startswith(continuation)
