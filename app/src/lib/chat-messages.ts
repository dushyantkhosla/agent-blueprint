import type { ContentBlock, Message } from './types';

export function blocks(message: Message | undefined): ContentBlock[] {
  if (!message || !Array.isArray(message.content)) return [];
  return message.content.filter((block): block is ContentBlock => Boolean(block) && typeof block === 'object');
}

export function messageText(message: Message | undefined): string {
  if (!message) return '';
  if (typeof message.content === 'string') return message.content;
  return blocks(message)
    .filter((block) => block.type === 'text')
    .map((block) => block.text ?? '')
    .join('\n')
    .trim();
}

export type ChatModelLabel = { provider: string; id: string; name: string };

/** Resolve the model that produced an assistant reply to the catalog's friendly name. */
export function modelDisplayName(
  message: Message | undefined,
  models: readonly ChatModelLabel[] = []
): string {
  if (!message) return '';
  const id = message.model ?? message.responseModel;
  if (!id) return '';
  const match = models.find(
    (model) => model.id === id && (!message.provider || model.provider === message.provider)
  );
  return match?.name ?? message.responseModel ?? id;
}

/** Compact stats line: model · duration · output throughput · time. */
export function assistantMessageStats(
  message: Message | undefined,
  models: readonly ChatModelLabel[] = []
): string {
  if (!message || message.role !== 'assistant') return '';
  const segments: string[] = [];
  const name = modelDisplayName(message, models);
  if (name) segments.push(name);

  const durationMs =
    typeof message.durationMs === 'number' && message.durationMs > 0 ? message.durationMs : undefined;
  if (durationMs !== undefined) {
    segments.push(durationMs < 1000 ? `${Math.round(durationMs)}ms` : `${(durationMs / 1000).toFixed(1)}s`);
  }

  const outputTokens = typeof message.usage?.output === 'number' ? message.usage.output : 0;
  if (outputTokens > 0 && durationMs !== undefined && durationMs >= 1000) {
    const tokensPerSecond = outputTokens / (durationMs / 1000);
    if (tokensPerSecond > 0) segments.push(`${tokensPerSecond.toFixed(1)} tok/s`);
  }

  const timestamp =
    typeof message.timestamp === 'number' && message.timestamp > 0 ? message.timestamp : undefined;
  if (timestamp !== undefined) segments.push(formatMessageTimestamp(timestamp));

  return segments.join(' · ');
}

function formatMessageTimestamp(ms: number): string {
  const date = new Date(ms);
  const time = date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
  const month = date.toLocaleDateString([], { month: 'short' });
  return `${time} on ${date.getDate()} ${month}`;
}

// Voice-originated turns are stored with a leading "[voice] " tag (see
// voice-gateway) so the agent knows to answer in spoken style; hide the
// implementation tag in the Chat transcript.
export const VOICE_TURN_PREFIX = '[voice] ';

export function userMessageText(message: Message | undefined): string {
  const text = messageText(message);
  return text.startsWith(VOICE_TURN_PREFIX) ? text.slice(VOICE_TURN_PREFIX.length) : text;
}

// User-facing wording for a run that ended without an answer. Raw runFailure
// reasons/details stay in the debug toggle; the transcript gets plain language.
export function runFailureUserMessage(reason: string): string {
  switch (reason) {
    case 'model_error':
    case 'no_model':
      return "I couldn't reach the model to finish that.";
    case 'turn_limit':
      return 'I hit the step limit before finishing that.';
    case 'aborted':
      return 'Stopped before answering.';
    case 'reset':
      return 'The conversation was reset before I could answer.';
    case 'nothing_to_answer':
      return 'There was nothing new to answer.';
    default:
      return "I couldn't finish that request.";
  }
}
