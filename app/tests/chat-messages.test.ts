// Behavior tests for Chat message text helpers, including the `[voice] `
// user-turn tag hiding that stays unchanged with gist rendering.
// Run from the repo root (or app/): node --experimental-strip-types --test app/tests/chat-messages.test.ts
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { messageText, runFailureUserMessage, userMessageText } from '../src/lib/chat-messages.ts';

describe('chat message text', () => {
  it('reads string content and joins text blocks', () => {
    assert.equal(messageText({ role: 'assistant', content: 'hello' }), 'hello');
    assert.equal(
      messageText({
        role: 'assistant',
        content: [
          { type: 'text', text: 'a' },
          { type: 'thinking', thinking: 'x' },
          { type: 'text', text: 'b' }
        ]
      }),
      'a\nb'
    );
    assert.equal(messageText(undefined), '');
  });

  it('hides the voice turn tag on user messages', () => {
    assert.equal(
      userMessageText({ role: 'user', content: '[voice] what is this?' }),
      'what is this?'
    );
    assert.equal(userMessageText({ role: 'user', content: 'typed question' }), 'typed question');
  });

  it('maps run failures to plain-language user messages', () => {
    assert.equal(runFailureUserMessage('model_error'), "I couldn't reach the model to finish that.");
    assert.equal(runFailureUserMessage('no_model'), "I couldn't reach the model to finish that.");
    assert.equal(runFailureUserMessage('turn_limit'), 'I hit the step limit before finishing that.');
    assert.equal(runFailureUserMessage('aborted'), 'Stopped before answering.');
    assert.equal(runFailureUserMessage('reset'), 'The conversation was reset before I could answer.');
    assert.equal(runFailureUserMessage('nothing_to_answer'), 'There was nothing new to answer.');
    assert.equal(runFailureUserMessage('interrupted'), "I couldn't finish that request.");
    assert.equal(runFailureUserMessage('faulted'), "I couldn't finish that request.");
  });
});

describe('Chat assistant reply rendering', () => {
  it('renders assistant text through the voice reply splitter', () => {
    const source = readFileSync(
      new URL('../src/routes/chat/+page.svelte', import.meta.url),
      'utf8'
    );
    assert.match(source, /splitVoiceReply\(text\)/);
    assert.match(source, /reply\.gist/);
    assert.match(source, /reply\.detail/);
    assert.ok(!source.includes('<Markdown content={text} />'));
  });
});

describe('Chat turn selector', () => {
  const source = readFileSync(
    new URL('../src/routes/chat/+page.svelte', import.meta.url),
    'utf8'
  );

  it('sends the selected model and thinking level and disables sending while busy', () => {
    assert.match(source, /\/api\/chat-models/);
    assert.match(source, /aria-label="Model"/);
    assert.match(source, /aria-label="Thinking level"/);
    assert.match(source, /model: \{ provider: chosenModel\.provider, id: chosenModel\.id \}/);
    assert.match(source, /sending \|\| busy/);
    assert.ok(!source.includes('queueMode'));
    assert.ok(!source.includes('?? chatModels[0]'));
  });

  it('uses the AI Elements prompt input and model selector compositions', () => {
    assert.match(source, /<InputGroup\.Root/);
    assert.match(source, /<InputGroup\.Textarea/);
    assert.match(source, /<DropdownMenu\.RadioGroup/);
    assert.doesNotMatch(source, /<select aria-label="(?:Model|Thinking level)"/);
  });
});

describe('chat sidebar', () => {
  it('distinguishes an untitled saved chat from the new-conversation action', () => {
    const source = readFileSync(new URL('../src/routes/chat/+page.svelte', import.meta.url), 'utf8');
    assert.match(source, /conversation\.title === 'New conversation' \? 'Untitled chat' : conversation\.title/);
  });
});

describe('Chat tool activity and error projection', () => {
  const source = readFileSync(
    new URL('../src/routes/chat/+page.svelte', import.meta.url),
    'utf8'
  );

  it('hides tool results, including errors, unless tool details are enabled', () => {
    assert.ok(!source.includes('showToolDetails || message.isError'));
    assert.match(source, /\{:else if message\?\.role === 'toolResult'\}\s*\{#if showToolDetails\}/);
  });

  it('gates raw retry, run-failure, compaction, and assistant error details behind the toggle', () => {
    assert.match(source, /showToolDetails\}\s*Model request failed, retrying:/);
    assert.match(source, /showToolDetails\}\s*Run ended without an answer: \{runFailure\.reason\}/);
    assert.match(source, /showToolDetails && runFailure\.detail/);
    assert.match(source, /showToolDetails\}\s*Compaction failed: \{compactionFailure\.error\}/);
    assert.match(source, /showToolDetails && message\.errorMessage\}\s*<p class="text-xs text-destructive">\{message\.errorMessage\}<\/p>/);

    assert.ok(source.includes('Temporary hiccup — trying again…'));
    assert.ok(source.includes('{runFailureUserMessage(runFailure.reason)}'));
    assert.ok(source.includes("Couldn't compact conversation context."));
    assert.ok(!source.includes("I couldn't finish that answer."));
  });
});
