/*
 * Runtime Voice contract for the SvelteKit app (browser and server safe).
 *
 * contracts/voice-contract.json is the single source of truth. This module
 * imports that artifact, validates its shape, and publishes typed constants and
 * sets so runtime code never re-declares protocol numbers or wire frame names.
 */

import rawContract from '../../../../contracts/voice-contract.json' with { type: 'json' };

export type SessionCookieGoldenVector = {
  token: string;
  digest: string;
};

export type VoiceContract = {
  session_cookie: {
    name: string;
    derivation_suffix: string;
    golden_vectors: SessionCookieGoldenVector[];
  };
  message_max_chars: number;
  voice_detail_marker: string;
  audio_start_kinds: string[];
  audio: {
    input_sample_rate: number;
    output_sample_rate: number;
    frame_samples: number;
    frame_bytes: number;
    frame_duration_ms: number;
  };
  wire_frames: {
    client_to_gateway: string[];
    gateway_to_client: string[];
  };
  voice_continuation_entry_kind: string;
};

export type ClientFrameType =
  | 'continue'
  | 'listen_start'
  | 'listen_stop'
  | 'pause_playback'
  | 'ping'
  | 'playback_drained'
  | 'playback_progress'
  | 'say'
  | 'tap_sentence'
  | 'text';

export type GatewayFrameType =
  | 'assistant_delta'
  | 'assistant_final'
  | 'audio_end'
  | 'audio_start'
  | 'bridge'
  | 'cue'
  | 'error'
  | 'greeting'
  | 'playback_state'
  | 'pong'
  | 'reply_sentences'
  | 'sentence_active'
  | 'session'
  | 'state'
  | 'stop_audio'
  | 'sync'
  | 'transcript'
  | 'user_transcript'
  | 'vad';

export type AudioStartKind = 'answer' | 'cue' | 'greeting' | 'offer' | 'error';

// Compile-time mirrors used only to check that the JSON artifact and the
// TypeScript unions above stay in lockstep at startup.
const EXPECTED_CLIENT_FRAME_TYPES = [
  'continue',
  'listen_start',
  'listen_stop',
  'pause_playback',
  'ping',
  'playback_drained',
  'playback_progress',
  'say',
  'tap_sentence',
  'text'
] as const satisfies readonly ClientFrameType[];

const EXPECTED_GATEWAY_FRAME_TYPES = [
  'assistant_delta',
  'assistant_final',
  'audio_end',
  'audio_start',
  'bridge',
  'cue',
  'error',
  'greeting',
  'playback_state',
  'pong',
  'reply_sentences',
  'sentence_active',
  'session',
  'state',
  'stop_audio',
  'sync',
  'transcript',
  'user_transcript',
  'vad'
] as const satisfies readonly GatewayFrameType[];

const EXPECTED_AUDIO_START_KINDS = [
  'answer',
  'cue',
  'greeting',
  'offer',
  'error'
] as const satisfies readonly AudioStartKind[];

function invalid(message: string): never {
  throw new Error(`Invalid Voice contract (contracts/voice-contract.json): ${message}`);
}

function asRecord(value: unknown, key: string): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) invalid(`${key} must be an object`);
  return value as Record<string, unknown>;
}

function asString(value: unknown, key: string): string {
  if (typeof value !== 'string' || !value.trim()) invalid(`${key} must be a non-empty string`);
  return value;
}

function asPositiveInt(value: unknown, key: string): number {
  if (typeof value !== 'number' || !Number.isInteger(value) || value <= 0) {
    invalid(`${key} must be a positive integer`);
  }
  return value;
}

function asStringList(value: unknown, key: string): string[] {
  if (!Array.isArray(value) || value.length === 0 || !value.every((item) => typeof item === 'string' && item.length > 0)) {
    invalid(`${key} must be a non-empty array of strings`);
  }
  if (new Set(value).size !== value.length) invalid(`${key} contains duplicates`);
  return value;
}

function assertSameSet(actual: readonly string[], expected: readonly string[], key: string): void {
  const actualSet = new Set(actual);
  const expectedSet = new Set(expected);
  if (actualSet.size !== expectedSet.size || expected.some((item) => !actualSet.has(item))) {
    invalid(`${key} does not match the declared frame/kind types`);
  }
}

/** Validate the contract artifact shape and internal consistency. */
export function validateVoiceContract(raw: unknown): VoiceContract {
  const root = asRecord(raw, 'root');
  const cookie = asRecord(root.session_cookie, 'session_cookie');
  asString(cookie.name, 'session_cookie.name');
  asString(cookie.derivation_suffix, 'session_cookie.derivation_suffix');
  if (!Array.isArray(cookie.golden_vectors) || cookie.golden_vectors.length < 2) {
    invalid('session_cookie.golden_vectors must contain at least two vectors');
  }
  for (const [index, vector] of cookie.golden_vectors.entries()) {
    const entry = asRecord(vector, `session_cookie.golden_vectors[${index}]`);
    asString(entry.token, `session_cookie.golden_vectors[${index}].token`);
    const digest = asString(entry.digest, `session_cookie.golden_vectors[${index}].digest`);
    if (!/^[0-9a-f]{64}$/.test(digest)) {
      invalid(`session_cookie.golden_vectors[${index}].digest must be a sha256 hex digest`);
    }
  }

  asPositiveInt(root.message_max_chars, 'message_max_chars');
  asString(root.voice_detail_marker, 'voice_detail_marker');
  asString(root.voice_continuation_entry_kind, 'voice_continuation_entry_kind');

  const audioStartKinds = asStringList(root.audio_start_kinds, 'audio_start_kinds');
  assertSameSet(audioStartKinds, EXPECTED_AUDIO_START_KINDS, 'audio_start_kinds');

  const audio = asRecord(root.audio, 'audio');
  const inputSampleRate = asPositiveInt(audio.input_sample_rate, 'audio.input_sample_rate');
  const outputSampleRate = asPositiveInt(audio.output_sample_rate, 'audio.output_sample_rate');
  const frameSamples = asPositiveInt(audio.frame_samples, 'audio.frame_samples');
  const frameBytes = asPositiveInt(audio.frame_bytes, 'audio.frame_bytes');
  const frameDurationMs = asPositiveInt(audio.frame_duration_ms, 'audio.frame_duration_ms');
  if (frameBytes !== frameSamples * 2) invalid('audio.frame_bytes must be audio.frame_samples * 2');
  if (frameDurationMs !== Math.round((frameSamples * 1000) / inputSampleRate)) {
    invalid('audio.frame_duration_ms must match audio.frame_samples at audio.input_sample_rate');
  }
  void outputSampleRate;

  const wire = asRecord(root.wire_frames, 'wire_frames');
  const clientToGateway = asStringList(wire.client_to_gateway, 'wire_frames.client_to_gateway');
  const gatewayToClient = asStringList(wire.gateway_to_client, 'wire_frames.gateway_to_client');
  assertSameSet(clientToGateway, EXPECTED_CLIENT_FRAME_TYPES, 'wire_frames.client_to_gateway');
  assertSameSet(gatewayToClient, EXPECTED_GATEWAY_FRAME_TYPES, 'wire_frames.gateway_to_client');

  return raw as VoiceContract;
}

export const VOICE_CONTRACT: VoiceContract = validateVoiceContract(rawContract);

export const SESSION_COOKIE_NAME: string = VOICE_CONTRACT.session_cookie.name;
export const SESSION_COOKIE_SUFFIX: string = VOICE_CONTRACT.session_cookie.derivation_suffix;
export const SESSION_COOKIE_GOLDEN_VECTORS: readonly SessionCookieGoldenVector[] =
  VOICE_CONTRACT.session_cookie.golden_vectors;

export const MESSAGE_MAX_CHARS: number = VOICE_CONTRACT.message_max_chars;
export const VOICE_DETAIL_MARKER: string = VOICE_CONTRACT.voice_detail_marker;
export const VOICE_CONTINUATION_ENTRY_KIND: string = VOICE_CONTRACT.voice_continuation_entry_kind;

export const AUDIO_START_KINDS: readonly AudioStartKind[] =
  VOICE_CONTRACT.audio_start_kinds as AudioStartKind[];
export const AUDIO_START_KIND_SET: ReadonlySet<string> = new Set(AUDIO_START_KINDS);

export const AUDIO_INPUT_SAMPLE_RATE: number = VOICE_CONTRACT.audio.input_sample_rate;
export const AUDIO_OUTPUT_SAMPLE_RATE: number = VOICE_CONTRACT.audio.output_sample_rate;
export const AUDIO_FRAME_SAMPLES: number = VOICE_CONTRACT.audio.frame_samples;
export const AUDIO_FRAME_BYTES: number = VOICE_CONTRACT.audio.frame_bytes;
export const AUDIO_FRAME_DURATION_MS: number = VOICE_CONTRACT.audio.frame_duration_ms;

export const CLIENT_FRAME_TYPES: readonly ClientFrameType[] =
  VOICE_CONTRACT.wire_frames.client_to_gateway as ClientFrameType[];
export const GATEWAY_FRAME_TYPES: readonly GatewayFrameType[] =
  VOICE_CONTRACT.wire_frames.gateway_to_client as GatewayFrameType[];
export const CLIENT_FRAME_TYPE_SET: ReadonlySet<string> = new Set(CLIENT_FRAME_TYPES);
export const GATEWAY_FRAME_TYPE_SET: ReadonlySet<string> = new Set(GATEWAY_FRAME_TYPES);

export function isClientFrameType(value: unknown): value is ClientFrameType {
  return typeof value === 'string' && CLIENT_FRAME_TYPE_SET.has(value);
}

export function isGatewayFrameType(value: unknown): value is GatewayFrameType {
  return typeof value === 'string' && GATEWAY_FRAME_TYPE_SET.has(value);
}

export function isAudioStartKind(value: unknown): value is AudioStartKind {
  return typeof value === 'string' && AUDIO_START_KIND_SET.has(value);
}
