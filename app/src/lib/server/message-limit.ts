/* Pure chat-message validation for the conversation messages route.
 * Only imports the browser-safe Voice contract module: no SvelteKit needed. */

import { MESSAGE_MAX_CHARS } from '../voice/contract.ts';

/** Maximum chat message length in characters, from the Voice contract. */
export const MAX_MESSAGE_CHARS = MESSAGE_MAX_CHARS;

export type MessageContentValidation =
  | { ok: true; content: string }
  | { ok: false; error: string };

/** Reject empty content and anything over the cap before it can be submitted. */
export function validateMessageContent(raw: unknown): MessageContentValidation {
  const content = typeof raw === 'string' ? raw : '';
  if (!content.trim()) return { ok: false, error: 'Message content is required' };
  if (content.length > MAX_MESSAGE_CHARS) {
    return { ok: false, error: `Message is too long (max ${MAX_MESSAGE_CHARS} characters).` };
  }
  return { ok: true, content };
}
