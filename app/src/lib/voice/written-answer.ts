// One Written answer parser for both the Chat and Voice screens.
//
// The stored text (and model-visible history) keeps the boundary marker and any
// stray voice tag lines; display hides them. This module owns the canonical
// fence-aware line scan matching voice-gateway's ``_FenceTracker`` and
// ``_candidate_status`` (spoken_reply.py), plus the marker constant from the
// runtime Voice contract. Chat uses ``splitWrittenAnswer`` for its gist/detail
// rendering; the Voice screen uses ``parseWrittenAnswer`` and
// ``buildVoiceAnswerView`` to mask marker lines without shifting raw offsets
// and to map gateway sentence spans onto display pieces.

import { VOICE_DETAIL_MARKER } from './contract.ts';

export { VOICE_DETAIL_MARKER };

// A stray voice-tag line is hidden like a later boundary marker but is not a
// boundary (the model occasionally echoes this tag before the gist).
export const VOICE_TAG_LINE = '[[voice]]';

export type WrittenAnswerOptions = { streaming?: boolean };

export type WrittenAnswerSections = {
  /** True when the reply contains a boundary marker outside fenced code. */
  hasMarker: boolean;
  /** The Spoken gist, or null when absent/empty. */
  gist: string | null;
  /** The detail text (or the whole reply when markerless), markers hidden. */
  detail: string;
};

export type VoiceSentenceSection = 'gist' | 'detail';

export type VoiceSentenceSpan = {
  id: number;
  raw_start: number;
  raw_end: number;
  section: VoiceSentenceSection;
};

export type WrittenAnswerSection = {
  section: VoiceSentenceSection;
  start: number;
  end: number;
  text: string;
};

export type ParsedWrittenAnswer = {
  hasMarker: boolean;
  /** Raw text with hidden marker lines blanked in place (same length). */
  masked: string;
  sections: WrittenAnswerSection[];
};

export type VoiceDisplayPiece = {
  text: string;
  sentenceId: number | null;
  active: boolean;
};

export type VoiceDisplaySection = {
  section: VoiceSentenceSection;
  pieces: VoiceDisplayPiece[];
};

export type VoiceAnswerView = {
  hasMarker: boolean;
  sections: VoiceDisplaySection[];
};

type MarkerStatus = 'prefix' | 'exact' | 'hidden' | 'no';
type FenceMark = { char: string; length: number };
type FenceStage = 'leading' | 'chars' | 'info' | 'prose' | 'invalid' | 'trailing';

type WrittenAnswerScan = {
  hasMarker: boolean;
  /** Raw text with hidden/held lines blanked in place (same length). */
  masked: string;
  /** Offset of the first boundary marker line and of the text after it. */
  gistEnd: number | null;
  detailStart: number | null;
  /** Visible raw lines before/after the boundary, with hidden/held lines dropped. */
  before: string;
  after: string;
};

/** Classify a potentially-marker or stray-tag line without its newline. */
function markerStatus(line: string): MarkerStatus {
  let index = 0;
  while (index < line.length && (line[index] === ' ' || line[index] === '\t')) index += 1;
  const rest = line.slice(index);
  if (rest === '') return 'prefix';
  if (rest === VOICE_DETAIL_MARKER) return 'exact';
  if (rest === VOICE_TAG_LINE) return 'hidden';
  if (rest.length < VOICE_DETAIL_MARKER.length && VOICE_DETAIL_MARKER.startsWith(rest)) {
    return 'prefix';
  }
  if (rest.length < VOICE_TAG_LINE.length && VOICE_TAG_LINE.startsWith(rest)) {
    return 'prefix';
  }
  if (
    rest.startsWith(VOICE_DETAIL_MARKER) &&
    [...rest.slice(VOICE_DETAIL_MARKER.length)].every((ch) => ch === ' ' || ch === '\t' || ch === '\r')
  ) {
    return 'exact';
  }
  if (
    rest.startsWith(VOICE_TAG_LINE) &&
    [...rest.slice(VOICE_TAG_LINE.length)].every((ch) => ch === ' ' || ch === '\t' || ch === '\r')
  ) {
    return 'hidden';
  }
  return 'no';
}

/** Line-oriented fenced-code tracker mirroring gateway's ``_FenceTracker``. */
class FenceTracker {
  inFence: FenceMark | null = null;
  private stage: FenceStage = 'leading';
  private char: string | null = null;
  private count = 0;
  private indent = 0;
  private open: FenceMark | null = null;

  resetLine(): void {
    this.stage = 'leading';
    this.char = null;
    this.count = 0;
    this.indent = 0;
    this.open = null;
  }

  track(ch: string): void {
    if (this.inFence === null) {
      if (this.stage === 'leading') {
        if ((ch === ' ' || ch === '\t') && this.indent < 3) this.indent += 1;
        else if (ch === '`' || ch === '~') {
          this.stage = 'chars';
          this.char = ch;
          this.count = 1;
        } else this.stage = 'prose';
      } else if (this.stage === 'chars') {
        if (ch === this.char) this.count += 1;
        else if (this.count >= 3 && this.char !== null) {
          this.open = { char: this.char, length: this.count };
          this.stage = 'info';
        } else this.stage = 'prose';
      }
      return;
    }

    const fence = this.inFence;
    if (this.stage === 'leading') {
      if ((ch === ' ' || ch === '\t') && this.indent < 3) this.indent += 1;
      else if (ch === fence.char) {
        this.stage = 'chars';
        this.char = fence.char;
        this.count = 1;
      } else this.stage = 'invalid';
    } else if (this.stage === 'chars') {
      if (ch === fence.char) this.count += 1;
      else if (ch === ' ' || ch === '\t') {
        if (this.count >= fence.length) this.stage = 'trailing';
        else this.stage = 'invalid';
      } else this.stage = 'invalid';
    } else if (this.stage === 'trailing') {
      if (ch !== ' ' && ch !== '\t') this.stage = 'invalid';
    }
  }

  newline(): void {
    if (this.inFence === null) {
      if (this.stage === 'chars' && this.char !== null && this.count >= 3) {
        this.inFence = { char: this.char, length: this.count };
      } else if (this.open !== null) {
        this.inFence = this.open;
      }
    } else if (
      (this.stage === 'chars' || this.stage === 'trailing') &&
      this.count >= this.inFence.length
    ) {
      this.inFence = null;
    }
    this.resetLine();
  }
}

function maskLine(chars: string[], start: number, end: number): void {
  for (let index = start; index < end; index++) {
    if (chars[index] !== '\r' && chars[index] !== '\n') chars[index] = ' ';
  }
}

function trimRange(masked: string, start: number, end: number): { start: number; end: number } {
  while (start < end && /\s/.test(masked[start]!)) start += 1;
  while (end > start && /\s/.test(masked[end - 1]!)) end -= 1;
  return { start, end };
}

function stripBoundaryNewlines(text: string): string {
  return text.replace(/^[\r\n]+/, '').replace(/[\r\n]+$/, '');
}

/**
 * The single line scanner for both screens: one fence tracker, one marker
 * classifier, and one rule for hidden/held lines.
 *
 * Outside fenced code, an exact marker line is the first boundary (later ones
 * are masked), a stray ``[[voice]]`` line is masked, and a trailing partial
 * marker candidate at end of text is held while streaming so it never flashes
 * as text. In streaming mode a whitespace-only trailing candidate is held too.
 */
function scanWrittenAnswer(raw: string, options: WrittenAnswerOptions = {}): WrittenAnswerScan {
  const chars = raw.split('');
  const fence = new FenceTracker();
  const streaming = options.streaming === true;
  const before: string[] = [];
  const after: string[] = [];
  let hasMarker = false;
  let gistEnd: number | null = null;
  let detailStart: number | null = null;

  let pos = 0;
  while (pos < raw.length) {
    const newline = raw.indexOf('\n', pos);
    const next = newline === -1 ? raw.length : newline + 1;
    const full = raw.slice(pos, next);
    const hasNewline = full.endsWith('\n');
    const content = hasNewline ? full.slice(0, -1) : full;
    const outsideFence = fence.inFence === null;
    for (const ch of content) fence.track(ch);

    const status = outsideFence ? markerStatus(content) : 'no';
    const holdTrailingPartial =
      !hasNewline && status === 'prefix' && (streaming || content.trim() !== '');
    if (status === 'exact' || status === 'hidden' || holdTrailingPartial) {
      if (status === 'exact' && !hasMarker) {
        hasMarker = true;
        gistEnd = pos;
        detailStart = next;
      }
      maskLine(chars, pos, pos + content.length);
      fence.resetLine();
      pos = next;
      continue;
    }

    if (!hasMarker) before.push(full);
    else after.push(full);
    if (hasNewline) fence.newline();
    else fence.resetLine();
    pos = next;
  }

  return {
    hasMarker,
    masked: chars.join(''),
    gistEnd,
    detailStart,
    before: before.join(''),
    after: after.join('')
  };
}

/** Chat rendering: split a Written answer into its Spoken gist and detail. */
export function splitWrittenAnswer(
  raw: string,
  options: WrittenAnswerOptions = {}
): WrittenAnswerSections {
  if (!raw) return { hasMarker: false, gist: null, detail: '' };

  const scan = scanWrittenAnswer(raw, options);
  if (!scan.hasMarker) {
    return { hasMarker: false, gist: null, detail: scan.before };
  }
  const gistText = stripBoundaryNewlines(scan.before);
  return {
    hasMarker: true,
    gist: gistText.trim() ? gistText : null,
    detail: stripBoundaryNewlines(scan.after)
  };
}

/** Voice screen: mask hidden lines in place and expose trimmed raw sections. */
export function parseWrittenAnswer(
  raw: string,
  options: WrittenAnswerOptions = {}
): ParsedWrittenAnswer {
  const scan = scanWrittenAnswer(raw, options);
  const sections: WrittenAnswerSection[] = [];
  if (scan.hasMarker && scan.gistEnd !== null && scan.detailStart !== null) {
    const gist = trimRange(scan.masked, 0, scan.gistEnd);
    if (gist.start < gist.end) {
      sections.push({
        section: 'gist',
        start: gist.start,
        end: gist.end,
        text: scan.masked.slice(gist.start, gist.end)
      });
    }
    const detail = trimRange(scan.masked, scan.detailStart, raw.length);
    if (detail.start < detail.end) {
      sections.push({
        section: 'detail',
        start: detail.start,
        end: detail.end,
        text: scan.masked.slice(detail.start, detail.end)
      });
    }
  } else {
    const gist = trimRange(scan.masked, 0, raw.length);
    if (gist.start < gist.end) {
      sections.push({
        section: 'gist',
        start: gist.start,
        end: gist.end,
        text: scan.masked.slice(gist.start, gist.end)
      });
    }
  }
  return { hasMarker: scan.hasMarker, masked: scan.masked, sections };
}

/** Voice screen: map gateway sentence spans onto highlighted display pieces. */
export function buildVoiceAnswerView(
  raw: string,
  sentences: VoiceSentenceSpan[],
  activeSentenceId: number | null,
  options: WrittenAnswerOptions = {}
): VoiceAnswerView {
  const parsed = parseWrittenAnswer(raw, options);
  const sections: VoiceDisplaySection[] = parsed.sections.map((section) => {
    const spans = sentences
      .filter(
        (span) =>
          span.section === section.section &&
          span.raw_end > section.start &&
          span.raw_start < section.end
      )
      .sort((left, right) => left.raw_start - right.raw_start);
    const pieces: VoiceDisplayPiece[] = [];
    let cursor = section.start;
    for (const span of spans) {
      const start = Math.max(cursor, span.raw_start);
      const end = Math.min(section.end, span.raw_end);
      if (start >= end) continue;
      if (start > cursor) {
        pieces.push({
          text: parsed.masked.slice(cursor, start),
          sentenceId: null,
          active: false
        });
      }
      pieces.push({
        text: parsed.masked.slice(start, end),
        sentenceId: span.id,
        active: span.id === activeSentenceId
      });
      cursor = end;
    }
    if (cursor < section.end) {
      pieces.push({
        text: parsed.masked.slice(cursor, section.end),
        sentenceId: null,
        active: false
      });
    }
    return { section: section.section, pieces };
  });
  return { hasMarker: parsed.hasMarker, sections };
}
