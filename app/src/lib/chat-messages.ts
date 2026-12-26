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
