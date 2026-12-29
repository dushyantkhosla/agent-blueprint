// Behavior and cross-runtime parity tests for the single Written answer parser.
// Run from the repo root (or app/):
// node --experimental-strip-types --test app/tests/written-answer.test.ts
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import vectors from '../../contracts/written-answer-vectors.json' with { type: 'json' };
import {
  VOICE_DETAIL_MARKER,
  buildVoiceAnswerView,
  parseWrittenAnswer,
  splitWrittenAnswer,
  type VoiceSentenceSpan
} from '../src/lib/voice/written-answer.ts';

function expand(text: string | null): string | null {
  return text === null ? null : text.replaceAll('{marker}', VOICE_DETAIL_MARKER);
}

function span(id: number, raw: string, text: string, section: 'gist' | 'detail'): VoiceSentenceSpan {
  const raw_start = raw.indexOf(text);
  assert.ok(raw_start >= 0, `fixture text not found: ${text}`);
  return { id, raw_start, raw_end: raw_start + text.length, section };
}

describe('splitWrittenAnswer (Chat)', () => {
  it('leaves markerless replies exactly as they are', () => {
    const raw = 'Plain answer with **markdown**.\n\n- one\n- two';
    const sections = splitWrittenAnswer(raw);
    assert.equal(sections.hasMarker, false);
    assert.equal(sections.gist, null);
    assert.equal(sections.detail, raw);
  });

  it('splits the first marker line into spoken gist and detail', () => {
    const raw = `I fixed it. Tests pass.\n${VOICE_DETAIL_MARKER}\nI changed \`parser.py\`.`;
    const sections = splitWrittenAnswer(raw);
    assert.equal(sections.hasMarker, true);
    assert.equal(sections.gist, 'I fixed it. Tests pass.');
    assert.equal(sections.detail, 'I changed `parser.py`.');
  });

  it('treats a marker inside fenced code as code content, not a boundary', () => {
    const raw = [
      'Before the code.',
      '```markdown',
      VOICE_DETAIL_MARKER,
      'still code',
      '```',
      'After the code.',
      VOICE_DETAIL_MARKER,
      'Detail text.'
    ].join('\n');
    const sections = splitWrittenAnswer(raw);
    assert.equal(sections.hasMarker, true);
    assert.equal(
      sections.gist,
      [
        'Before the code.',
        '```markdown',
        VOICE_DETAIL_MARKER,
        'still code',
        '```',
        'After the code.'
      ].join('\n')
    );
    assert.equal(sections.detail, 'Detail text.');
  });

  it('is markerless when the only marker sits inside a code fence', () => {
    const raw = ['Before.', '```', VOICE_DETAIL_MARKER, '```', 'After.'].join('\n');
    const sections = splitWrittenAnswer(raw);
    assert.equal(sections.hasMarker, false);
    assert.equal(sections.gist, null);
    assert.equal(sections.detail, raw);
  });

  it('hides later marker lines after the boundary', () => {
    const raw = [
      'Gist one.',
      VOICE_DETAIL_MARKER,
      'Detail one.',
      VOICE_DETAIL_MARKER,
      'Detail two.'
    ].join('\n');
    const sections = splitWrittenAnswer(raw);
    assert.equal(sections.hasMarker, true);
    assert.equal(sections.gist, 'Gist one.');
    assert.equal(sections.detail, 'Detail one.\nDetail two.');
  });

  it('hides marker lines and has no gist when the marker comes first', () => {
    const raw = [
      VOICE_DETAIL_MARKER,
      'First detail.',
      `  ${VOICE_DETAIL_MARKER}  `,
      'Second detail.'
    ].join('\n');
    const sections = splitWrittenAnswer(raw);
    assert.equal(sections.hasMarker, true);
    assert.equal(sections.gist, null);
    assert.equal(sections.detail, 'First detail.\nSecond detail.');
  });

  it('drops a trailing partial marker at end of text while streaming', () => {
    const sections = splitWrittenAnswer('All done here.\n[[voice-det');
    assert.equal(sections.hasMarker, false);
    assert.equal(sections.gist, null);
    assert.equal(sections.detail, 'All done here.\n');
  });

  it('keeps a partial marker that ended with a newline as ordinary text', () => {
    const raw = 'All done here.\n[[voice-det\nNext line.';
    const sections = splitWrittenAnswer(raw);
    assert.equal(sections.hasMarker, false);
    assert.equal(sections.detail, raw);
  });

  it('hides stray [[voice]] tag lines without treating them as a boundary', () => {
    const raw = ['[[voice]]', 'Gist.', VOICE_DETAIL_MARKER, '[[voice]]', 'Detail.'].join('\n');
    const sections = splitWrittenAnswer(raw);
    assert.equal(sections.hasMarker, true);
    assert.equal(sections.gist, 'Gist.');
    assert.equal(sections.detail, 'Detail.');
  });

  it('hides stray [[voice]] tag lines in markerless replies', () => {
    const raw = ['[[voice]]', 'Plain answer.'].join('\n');
    const sections = splitWrittenAnswer(raw);
    assert.equal(sections.hasMarker, false);
    assert.equal(sections.gist, null);
    assert.equal(sections.detail, 'Plain answer.');
  });

  it('treats a trailing full marker line at end of text as a boundary', () => {
    const sections = splitWrittenAnswer(`All done here.\n${VOICE_DETAIL_MARKER}`);
    assert.equal(sections.hasMarker, true);
    assert.equal(sections.gist, 'All done here.');
    assert.equal(sections.detail, '');
  });

  it('accepts CRLF and surrounding whitespace on a marker line', () => {
    const raw = `Spoken gist here.\r\n  ${VOICE_DETAIL_MARKER}  \r\nDetail sentence here.`;
    const sections = splitWrittenAnswer(raw);
    assert.equal(sections.hasMarker, true);
    assert.equal(sections.gist, 'Spoken gist here.');
    assert.equal(sections.detail, 'Detail sentence here.');
  });
});

describe('parseWrittenAnswer (Voice masking and ranges)', () => {
  it('hides the boundary marker and splits gist lead from detail', () => {
    const raw = `The fix is in. Tests pass.\n${VOICE_DETAIL_MARKER}\nI changed \`/workspace/parser.py\`.\n\nMore detail.`;
    const parsed = parseWrittenAnswer(raw);
    assert.equal(parsed.hasMarker, true);
    assert.deepEqual(
      parsed.sections.map((section) => section.section),
      ['gist', 'detail']
    );
    assert.equal(parsed.sections[0]!.text, 'The fix is in. Tests pass.');
    assert.equal(parsed.sections[1]!.text, 'I changed `/workspace/parser.py`.\n\nMore detail.');
    assert.ok(!parsed.masked.includes(VOICE_DETAIL_MARKER));
    assert.equal(parsed.masked.length, raw.length);
  });

  it('renders markerless replies as a single gist section', () => {
    const raw = 'Just a plain answer. Nothing hidden.';
    const parsed = parseWrittenAnswer(raw);
    assert.equal(parsed.hasMarker, false);
    assert.deepEqual(
      parsed.sections.map((section) => section.section),
      ['gist']
    );
    assert.equal(parsed.sections[0]!.text, raw);
  });

  it('ignores markers inside fenced code and hides later marker lines', () => {
    const raw = `Before.\n\`\`\`\n${VOICE_DETAIL_MARKER}\ncode\n\`\`\`\nAfter.\n${VOICE_DETAIL_MARKER}\nDetail.`;
    const parsed = parseWrittenAnswer(raw);
    assert.equal(parsed.hasMarker, true);
    assert.equal(parsed.sections[0]!.section, 'gist');
    assert.match(parsed.sections[0]!.text, /^Before\./);
    assert.match(parsed.sections[0]!.text, /After\.$/);
    assert.equal(parsed.sections[1]!.text, 'Detail.');
    // Only the marker inside the code fence remains (it is code content).
    assert.equal(parsed.masked.indexOf(VOICE_DETAIL_MARKER), raw.indexOf(VOICE_DETAIL_MARKER));
    assert.equal(parsed.masked.lastIndexOf(VOICE_DETAIL_MARKER), raw.indexOf(VOICE_DETAIL_MARKER));
  });

  it('handles CRLF and padded marker lines', () => {
    const raw = `Gist here.\r\n  ${VOICE_DETAIL_MARKER}  \r\nDetail here.`;
    const parsed = parseWrittenAnswer(raw);
    assert.equal(parsed.hasMarker, true);
    assert.deepEqual(
      parsed.sections.map((section) => [section.section, section.text]),
      [
        ['gist', 'Gist here.'],
        ['detail', 'Detail here.']
      ]
    );
    assert.ok(!parsed.masked.includes(VOICE_DETAIL_MARKER));
  });

  it('hides a trailing partial marker while streaming', () => {
    const streaming = parseWrittenAnswer('Gist line.\n[[voice-', { streaming: true });
    assert.deepEqual(
      streaming.sections.map((section) => [section.section, section.text]),
      [['gist', 'Gist line.']]
    );
    assert.ok(!streaming.masked.includes('[[voice-'));

    const inline = parseWrittenAnswer(`Use ${VOICE_DETAIL_MARKER} literally.`, { streaming: true });
    assert.equal(inline.hasMarker, false);
    assert.equal(inline.sections[0]!.text, `Use ${VOICE_DETAIL_MARKER} literally.`);
  });

  it('hides stray [[voice]] tag lines while keeping offsets', () => {
    const raw = `[[voice]]\nGist here.\n${VOICE_DETAIL_MARKER}\n[[voice]]\nDetail here.`;
    const parsed = parseWrittenAnswer(raw);
    assert.equal(parsed.hasMarker, true);
    assert.deepEqual(
      parsed.sections.map((section) => [section.section, section.text]),
      [
        ['gist', 'Gist here.'],
        ['detail', 'Detail here.']
      ]
    );
    assert.equal(parsed.masked.length, raw.length);
    assert.ok(!parsed.masked.includes('[[voice'));
  });

  it('treats a marker-first reply as detail only', () => {
    const parsed = parseWrittenAnswer(`${VOICE_DETAIL_MARKER}\nDetail only.`);
    assert.equal(parsed.hasMarker, true);
    assert.deepEqual(
      parsed.sections.map((section) => [section.section, section.text]),
      [['detail', 'Detail only.']]
    );
  });
});

describe('buildVoiceAnswerView (gateway sentence spans and highlight)', () => {
  const raw = `First gist sentence. Second gist sentence.\n${VOICE_DETAIL_MARKER}\nDetail sentence one. Detail sentence two.`;
  const sentences: VoiceSentenceSpan[] = [
    span(0, raw, 'First gist sentence.', 'gist'),
    span(1, raw, 'Second gist sentence.', 'gist'),
    span(2, raw, 'Detail sentence one.', 'detail'),
    span(3, raw, 'Detail sentence two.', 'detail')
  ];

  it('highlights only the active gateway sentence span', () => {
    const view = buildVoiceAnswerView(raw, sentences, 1);
    assert.deepEqual(
      view.sections.map((section) => section.section),
      ['gist', 'detail']
    );
    const active = view.sections.flatMap((section) => section.pieces).filter((piece) => piece.active);
    assert.equal(active.length, 1);
    assert.equal(active[0]!.sentenceId, 1);
    assert.equal(active[0]!.text, 'Second gist sentence.');
    const text = view.sections.flatMap((section) => section.pieces.map((piece) => piece.text)).join('');
    assert.ok(!text.includes(VOICE_DETAIL_MARKER));
  });

  it('highlights a detail sentence when playback resumes into the detail', () => {
    const view = buildVoiceAnswerView(raw, sentences, 3);
    const detail = view.sections.find((section) => section.section === 'detail')!;
    const active = detail.pieces.filter((piece) => piece.active);
    assert.equal(active.length, 1);
    assert.equal(active[0]!.sentenceId, 3);
    assert.equal(active[0]!.text, 'Detail sentence two.');
    assert.equal(
      view.sections.find((section) => section.section === 'gist')!.pieces.some((piece) => piece.active),
      false
    );
  });

  it('keeps trailing streamed text unsegmented until the gateway sends a span', () => {
    const streamingRaw = `Gist. \n${VOICE_DETAIL_MARKER}\nDetail one. Still streaming detail`;
    const view = buildVoiceAnswerView(
      streamingRaw,
      [span(0, streamingRaw, 'Gist.', 'gist'), span(1, streamingRaw, 'Detail one.', 'detail')],
      null,
      { streaming: true }
    );
    const detail = view.sections.find((section) => section.section === 'detail')!;
    const tail = detail.pieces.filter((piece) => piece.sentenceId === null);
    assert.equal(tail.length, 1);
    assert.equal(tail[0]!.text, ' Still streaming detail');
    assert.equal(detail.pieces.filter((piece) => piece.sentenceId === 1).length, 1);
  });
});

describe('shared Written answer parity vectors (app vs gateway)', () => {
  for (const vector of vectors.vectors) {
    it(vector.name, () => {
      const raw = vector.raw.replaceAll('{marker}', VOICE_DETAIL_MARKER);
      const split = splitWrittenAnswer(raw);
      const parsed = parseWrittenAnswer(raw);

      assert.equal(split.hasMarker, vector.hasMarker);
      assert.equal(split.gist, expand(vector.gist));
      assert.equal(split.detail, expand(vector.detail));

      assert.equal(parsed.hasMarker, vector.hasMarker);
      assert.equal(vector.gateway.marker_seen, vector.hasMarker);
      assert.equal(parsed.masked.length, raw.length);
      assert.deepEqual(
        parsed.sections.map((section) => [section.section, section.text]),
        vector.sections.map(([section, text]) => [section, expand(text)])
      );
      for (const section of parsed.sections) {
        assert.ok(section.start >= 0 && section.end <= raw.length && section.start < section.end);
        assert.equal(parsed.masked.slice(section.start, section.end), section.text);
      }

      const offsets: number[] = [];
      let at = parsed.masked.indexOf(VOICE_DETAIL_MARKER);
      while (at !== -1) {
        offsets.push(at);
        at = parsed.masked.indexOf(VOICE_DETAIL_MARKER, at + 1);
      }
      assert.deepEqual(offsets, vector.maskedMarkerOffsets);

      // Streaming mode only differs for whitespace-only trailing candidates.
      assert.deepEqual(splitWrittenAnswer(raw, { streaming: true }), split);
      assert.deepEqual(
        parseWrittenAnswer(raw, { streaming: true }).sections.map((s) => [s.section, s.text]),
        parsed.sections.map((s) => [s.section, s.text])
      );
    });
  }
});
