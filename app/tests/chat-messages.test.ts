// Behavior tests for Chat message text helpers, including the `[voice] `
// user-turn tag hiding that stays unchanged with gist rendering.
// Run from the repo root (or app/): node --experimental-strip-types --test app/tests/chat-messages.test.ts
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  assistantMessageStats,
  messageText,
  runFailureUserMessage,
  userMessageText
} from '../src/lib/chat-messages.ts';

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
  const source = readFileSync(
    new URL('../src/routes/chat/+page.svelte', import.meta.url),
    'utf8'
  );

  it('renders assistant text through the voice reply splitter', () => {
    assert.match(source, /splitVoiceReply\(text\)/);
    assert.match(source, /reply\.gist/);
    assert.match(source, /reply\.detail/);
    assert.ok(!source.includes('<Markdown content={text} />'));
  });

  it('shows response stats unconditionally below every assistant message', () => {
    assert.match(source, /\{@const stats = assistantMessageStats\(message, chatModels\)\}/);
    assert.match(source, /\{#if stats\}\s*<div[^>]*>\s*\{stats\}\s*<\/div>/);
    const statsSnippet = source.split('{#snippet assistantMessage(')[1]?.split('{/snippet}')[0] ?? '';
    assert.doesNotMatch(statsSnippet, /showToolDetails.*stats|stats.*showToolDetails/);
  });
});

describe('assistantMessageStats', () => {
  const models = [
    { provider: 'opencode-go', id: 'muse-ember-1.1', name: 'Muse Ember 1.1' }
  ];
  const earlier = new Date(2026, 11, 28, 11, 56).getTime();
  const today = new Date(2026, 11, 29, 13, 49).getTime();

  it('formats model, duration, output throughput, and timestamp with date', () => {
    const stats = assistantMessageStats(
      {
        role: 'assistant',
        content: 'hello',
        provider: 'opencode-go',
        model: 'muse-ember-1.1',
        durationMs: 25800,
        usage: { output: 4225 },
        timestamp: earlier
      },
      models
    );
    assert.match(stats, /^Muse Ember 1\.1 · 25\.8s · 163\.8 tok\/s · 11:56 on 28 Dec$/);
  });

  it('always includes the date and skips missing duration/usage', () => {
    const stats = assistantMessageStats(
      { role: 'assistant', content: 'hello', model: 'muse-ember-1.1', timestamp: today },
      models
    );
    assert.match(stats, /^Muse Ember 1\.1 · 13:49 on 29 Dec$/);
  });

  it('falls back to responseModel or raw model id for unknown models', () => {
    assert.equal(
      assistantMessageStats({ role: 'assistant', model: 'custom-id', responseModel: 'concrete-model' }, models),
      'concrete-model'
    );
    assert.equal(
      assistantMessageStats({ role: 'assistant', model: 'custom-id' }, models),
      'custom-id'
    );
    assert.equal(assistantMessageStats({ role: 'user', content: 'hi' }, models), '');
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

describe('sidebar Skills entry', () => {
  const source = readFileSync(
    new URL('../src/routes/chat/+page.svelte', import.meta.url),
    'utf8'
  );

  it('lists discovered skills in a dialog with their full body', () => {
    assert.match(source, /<BookOpen \/> Skills[\s\S]*?<Sidebar\.MenuBadge>\{skills\.length\}<\/Sidebar\.MenuBadge>/);
    assert.match(source, /api<\{ skills: SkillInfo\[\] \}>\('\/api\/skills'\)/);
    assert.match(source, /bind:open=\{skillsOpen\}/);
    assert.match(source, /\{skill\.name\}/);
    assert.match(source, /\{skill\.description\}/);
    assert.match(source, /\{skill\.body\}/);
  });
});

describe('transcript spacing', () => {
  const source = readFileSync(
    new URL('../src/routes/chat/+page.svelte', import.meta.url),
    'utf8'
  );

  it('halves the vertical gap between messages', () => {
    assert.match(source, /max-w-3xl space-y-3 px-4 py-6/);
  });
});

describe('composer Enter behavior', () => {
  const source = readFileSync(
    new URL('../src/routes/chat/+page.svelte', import.meta.url),
    'utf8'
  );

  it('does not send on Enter for touch keyboards and hints a newline key', () => {
    assert.match(source, /matchMedia\('\(pointer: coarse\)'\)/);
    assert.match(source, /if \(coarsePointer && !event\.ctrlKey && !event\.metaKey\) return;/);
    assert.match(source, /enterkeyhint=\{coarsePointer \? 'enter' : 'send'\}/);
    // The always-visible submit button remains the touch send action.
    assert.match(source, /<InputGroup\.Button type="submit"[^>]*aria-label="Send message"/);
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
