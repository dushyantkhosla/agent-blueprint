// Conformance tests for the runtime Voice contract module and its consumers.
// Run from the repo root: node --experimental-strip-types --test app/tests/voice-contract.test.ts
// Requires Node >= 22.6 (type stripping); no npm packages needed.
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import rawContract from '../../contracts/voice-contract.json' with { type: 'json' };
import {
  AUDIO_FRAME_BYTES,
  AUDIO_FRAME_DURATION_MS,
  AUDIO_FRAME_SAMPLES,
  AUDIO_INPUT_SAMPLE_RATE,
  AUDIO_OUTPUT_SAMPLE_RATE,
  AUDIO_START_KINDS,
  CLIENT_FRAME_TYPES,
  CLIENT_FRAME_TYPE_SET,
  GATEWAY_FRAME_TYPES,
  GATEWAY_FRAME_TYPE_SET,
  MESSAGE_MAX_CHARS,
  SESSION_COOKIE_GOLDEN_VECTORS,
  SESSION_COOKIE_NAME,
  SESSION_COOKIE_SUFFIX,
  VOICE_CONTRACT,
  VOICE_CONTINUATION_ENTRY_KIND,
  VOICE_DETAIL_MARKER,
  isAudioStartKind,
  isClientFrameType,
  isGatewayFrameType,
  validateVoiceContract
} from '../src/lib/voice/contract.ts';
import { SESSION_COOKIE, sessionCookieValue } from '../src/lib/server/auth.ts';
import { MAX_MESSAGE_CHARS, validateMessageContent } from '../src/lib/server/message-limit.ts';
import { VOICE_CONTINUATION_KIND } from '../src/lib/voice/continuation-entry.ts';
import { VOICE_DETAIL_MARKER as REPLY_DETAIL_MARKER } from '../src/lib/voice/written-answer.ts';
import { VoiceSession } from '../src/lib/voice/voice-session.svelte.ts';

// VoiceSession uses Svelte runes; plain Node needs a passthrough for $state.
Object.assign(globalThis, { $state: <T>(value: T): T => value });

type SessionInternals = {
  wantConnected: boolean;
  connected: boolean;
  listening: boolean;
  ws: { readyState: number; send: (data: unknown) => void } | null;
  micCtx: unknown;
  micOutBuf: Float32Array;
  openSegment: { sample_rate: number } | null;
  ensurePlaybackCtx: () => unknown;
  handleFrame: (frame: Record<string, unknown>) => void;
  sendJson: (payload: { type: string; [key: string]: unknown }) => boolean;
  onWorkletChunk: (samples: Float32Array) => void;
  playbackOnStart: (frame: Record<string, unknown>) => void;
};

function newSession(): { session: VoiceSession; internals: SessionInternals } {
  const session = new VoiceSession({ autoStart: false });
  const internals = session as unknown as SessionInternals;
  internals.wantConnected = true;
  return { session, internals };
}

const savedToken = process.env.PWA_AUTH_TOKEN;

function restoreToken(): void {
  if (savedToken === undefined) delete process.env.PWA_AUTH_TOKEN;
  else process.env.PWA_AUTH_TOKEN = savedToken;
}

describe('voice contract: schema and validation', () => {
  it('exports the exact contract artifact', () => {
    assert.deepEqual(VOICE_CONTRACT, rawContract);
    assert.deepEqual(validateVoiceContract(rawContract), rawContract);
  });

  it('rejects missing, inconsistent, or malformed contract shapes', () => {
    const badShapes: unknown[] = [
      null,
      {},
      { ...rawContract, message_max_chars: '12000' },
      { ...rawContract, audio: { ...rawContract.audio, frame_bytes: AUDIO_FRAME_SAMPLES } },
      {
        ...rawContract,
        audio: { ...rawContract.audio, frame_duration_ms: AUDIO_FRAME_DURATION_MS + 1 }
      },
      {
        ...rawContract,
        session_cookie: {
          ...rawContract.session_cookie,
          golden_vectors: [{ token: 'x', digest: 'not-a-digest' }]
        }
      },
      {
        ...rawContract,
        wire_frames: {
          ...rawContract.wire_frames,
          client_to_gateway: [...rawContract.wire_frames.client_to_gateway, 'ping']
        }
      }
    ];
    for (const bad of badShapes) {
      assert.throws(() => validateVoiceContract(bad), /Invalid Voice contract/);
    }
  });
});

describe('voice contract: session cookie', () => {
  it('uses the contract cookie name and derivation suffix', () => {
    assert.equal(SESSION_COOKIE, SESSION_COOKIE_NAME);
    assert.equal(SESSION_COOKIE_NAME, rawContract.session_cookie.name);
    assert.equal(SESSION_COOKIE_SUFFIX, rawContract.session_cookie.derivation_suffix);
    assert.ok(SESSION_COOKIE_SUFFIX.length > 0);
    assert.deepEqual(SESSION_COOKIE_GOLDEN_VECTORS, rawContract.session_cookie.golden_vectors);
    assert.ok(SESSION_COOKIE_GOLDEN_VECTORS.length >= 2);
  });

  for (const vector of SESSION_COOKIE_GOLDEN_VECTORS) {
    it(`derives the expected digest for ${vector.token}`, async () => {
      const { createHash } = await import('node:crypto');
      assert.equal(
        createHash('sha256').update(`${vector.token}:${SESSION_COOKIE_SUFFIX}`).digest('hex'),
        vector.digest
      );
      process.env.PWA_AUTH_TOKEN = vector.token;
      try {
        assert.equal(sessionCookieValue(), vector.digest);
      } finally {
        restoreToken();
      }
    });
  }
});

describe('voice contract: message character cap', () => {
  it('uses the contract cap and enforces it at the boundary', () => {
    const cap = rawContract.message_max_chars;
    assert.equal(MESSAGE_MAX_CHARS, cap);
    assert.equal(MAX_MESSAGE_CHARS, MESSAGE_MAX_CHARS);
    const atCap = 'a'.repeat(cap);
    assert.deepEqual(validateMessageContent(atCap), { ok: true, content: atCap });
    const overCap = validateMessageContent('a'.repeat(cap + 1));
    assert.equal(overCap.ok, false);
    if (!overCap.ok) assert.match(overCap.error, new RegExp(String(cap)));
  });
});

describe('voice contract: reply marker and continuation entry', () => {
  it('uses the contract voice detail marker', () => {
    assert.equal(REPLY_DETAIL_MARKER, VOICE_DETAIL_MARKER);
    assert.equal(VOICE_DETAIL_MARKER, rawContract.voice_detail_marker);
  });

  it('uses the contract display-only continuation entry kind', () => {
    assert.equal(VOICE_CONTINUATION_KIND, VOICE_CONTINUATION_ENTRY_KIND);
    assert.equal(VOICE_CONTINUATION_ENTRY_KIND, rawContract.voice_continuation_entry_kind);
  });
});

describe('voice contract: browser audio constants', () => {
  it('matches the contract audio config', () => {
    const audio = rawContract.audio;
    assert.equal(AUDIO_INPUT_SAMPLE_RATE, audio.input_sample_rate);
    assert.equal(AUDIO_OUTPUT_SAMPLE_RATE, audio.output_sample_rate);
    assert.equal(AUDIO_FRAME_SAMPLES, audio.frame_samples);
    assert.equal(AUDIO_FRAME_BYTES, audio.frame_bytes);
    assert.equal(AUDIO_FRAME_DURATION_MS, audio.frame_duration_ms);
    assert.equal(AUDIO_FRAME_BYTES, AUDIO_FRAME_SAMPLES * 2);
  });

  it('sizes the audio worklet frame from processorOptions and posts contract-sized frames', async () => {
    const posted: Float32Array[] = [];
    let Processor: new (options?: { processorOptions?: { frameSamples?: number } }) => {
      process: (inputs: Float32Array[][]) => boolean;
    };
    Object.assign(globalThis, {
      AudioWorkletProcessor: class {
        port = { postMessage: (data: Float32Array) => posted.push(data) };
      },
      registerProcessor: (name: string, cls: typeof Processor) => {
        assert.equal(name, 'pcm-capture');
        Processor = cls;
      }
    });
    await import(new URL('../static/voice-pcm-worklet.js', import.meta.url).href);
    assert.ok(Processor!);
    assert.throws(
      () => new Processor!(),
      /processorOptions\.frameSamples/
    );
    assert.throws(
      () => new Processor!({ processorOptions: { frameSamples: 0 } }),
      /processorOptions\.frameSamples/
    );

    const processor = new Processor!({ processorOptions: { frameSamples: AUDIO_FRAME_SAMPLES } });
    assert.equal(
      processor.process([[new Float32Array(AUDIO_FRAME_SAMPLES * 2 + 7)]]),
      true
    );
    assert.equal(posted.length, 2);
    for (const frame of posted) assert.equal(frame.length, AUDIO_FRAME_SAMPLES);
  });

  it('batches browser capture into contract-sized PCM frames', () => {
    const { internals } = newSession();
    internals.connected = true;
    internals.listening = true;
    const sent: ArrayBuffer[] = [];
    internals.ws = { readyState: WebSocket.OPEN, send: (data) => sent.push(data as ArrayBuffer) };
    internals.onWorkletChunk(new Float32Array(AUDIO_FRAME_SAMPLES * 2 + 7));
    assert.equal(sent.length, 2);
    for (const frame of sent) assert.equal(frame.byteLength, AUDIO_FRAME_BYTES);
    assert.equal(internals.micOutBuf.length, 7);
  });

  it('uses the contract output sample rate for playback segments', () => {
    const { internals } = newSession();
    internals.ensurePlaybackCtx = () => null;
    internals.playbackOnStart({ generation: 0, segment_id: 1 });
    assert.equal(internals.openSegment?.sample_rate, AUDIO_OUTPUT_SAMPLE_RATE);
  });
});

describe('voice contract: browser wire frames', () => {
  it('publishes contract client and gateway frame sets', () => {
    assert.deepEqual([...CLIENT_FRAME_TYPES], rawContract.wire_frames.client_to_gateway);
    assert.deepEqual([...GATEWAY_FRAME_TYPES], rawContract.wire_frames.gateway_to_client);
    assert.equal(CLIENT_FRAME_TYPE_SET.size, CLIENT_FRAME_TYPES.length);
    assert.equal(GATEWAY_FRAME_TYPE_SET.size, GATEWAY_FRAME_TYPES.length);
    assert.equal(isClientFrameType('say'), true);
    assert.equal(isClientFrameType('not_a_frame'), false);
    assert.equal(isGatewayFrameType('assistant_delta'), true);
    assert.equal(isGatewayFrameType('not_a_frame'), false);
    assert.equal(isAudioStartKind('error'), true);
    assert.equal(isAudioStartKind('nope'), false);
    assert.deepEqual([...AUDIO_START_KINDS], rawContract.audio_start_kinds);
  });

  it('accepts contract gateway frames, ignores unknown frames, and wires live reply UI state', () => {
    const { session, internals } = newSession();
    internals.ensurePlaybackCtx = () => null;
    for (const type of GATEWAY_FRAME_TYPES) {
      assert.doesNotThrow(() => internals.handleFrame({ type }), `failed handling ${type}`);
    }
    internals.handleFrame({ type: 'assistant_delta', delta: 'Hello', run_key: 'r1' });
    assert.equal(session.answers.at(-1)?.text, 'Hello');
    internals.handleFrame({
      type: 'reply_sentences',
      reply_id: 'r1',
      sentences: [{ id: 0, raw_start: 0, raw_end: 5, section: 'gist' }],
      complete: true
    });
    assert.deepEqual(session.answers.at(-1)?.sentences, [
      { id: 0, raw_start: 0, raw_end: 5, section: 'gist' }
    ]);
    internals.handleFrame({ type: 'sentence_active', reply_id: 'r1', sentence_id: 0 });
    assert.equal(session.answers.at(-1)?.activeSentenceId, 0);

    session.status = 'idle';
    internals.handleFrame({ type: 'not_in_contract' });
    assert.equal(session.status, 'idle');
  });

  it('sends only contract client frame types', () => {
    const { session, internals } = newSession();
    internals.ensurePlaybackCtx = () => null;
    const sent: Array<Record<string, unknown>> = [];
    internals.ws = {
      readyState: WebSocket.OPEN,
      send: (data) => sent.push(JSON.parse(String(data)) as Record<string, unknown>)
    };

    assert.equal(internals.sendJson({ type: 'not_in_contract' }), false);
    assert.equal(sent.length, 0);

    session.connected = true;
    assert.equal(session.say('Hi'), true);
    assert.equal(session.continuePlayback(), true);
    assert.equal(session.pausePlayback(), true);
    assert.equal(session.tapSentence('r1', 0), true);
    assert.equal(
      internals.sendJson({
        type: 'playback_progress',
        generation: 0,
        sentence_id: 0,
        state: 'started'
      }),
      true
    );
    assert.ok(sent.length >= 5);
    for (const frame of sent) {
      assert.ok(
        CLIENT_FRAME_TYPE_SET.has(String(frame.type)),
        `browser sent unknown frame type: ${String(frame.type)}`
      );
    }
    assert.deepEqual(
      [...new Set(sent.map((frame) => String(frame.type)))].sort(),
      ['continue', 'pause_playback', 'playback_progress', 'say', 'tap_sentence']
    );
  });
});
