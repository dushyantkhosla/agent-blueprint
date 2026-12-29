// Behavior tests for hiding conversation entries from the sidebar's Recent chats.
// node --experimental-strip-types --test app/tests/hidden-conversations.test.ts
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  HIDDEN_CONVERSATIONS_KEY,
  hiddenConversations,
  readHiddenConversationIds,
  storeHiddenConversationIds,
  visibleConversations,
  withHiddenId,
  withoutHiddenId
} from '../src/lib/hidden-conversations.ts';

function withStorage(seed: Record<string, string> = {}, run: () => void) {
  const previous = globalThis.localStorage;
  const data = new Map(Object.entries(seed));
  (globalThis as { localStorage?: unknown }).localStorage = {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => void data.set(key, value),
    removeItem: (key: string) => void data.delete(key)
  };
  try {
    run();
  } finally {
    if (previous === undefined) delete (globalThis as { localStorage?: unknown }).localStorage;
    else (globalThis as { localStorage?: unknown }).localStorage = previous;
  }
}

describe('hidden conversation persistence', () => {
  it('reads and stores a set of positive integer ids', () => {
    withStorage({}, () => {
      assert.deepEqual([...readHiddenConversationIds()], []);
      const hidden = withHiddenId(new Set(), 12);
      storeHiddenConversationIds(hidden);
      assert.deepEqual([...readHiddenConversationIds()], [12]);
      assert.equal(JSON.parse(globalThis.localStorage.getItem(HIDDEN_CONVERSATIONS_KEY) ?? 'null')?.[0], 12);
      storeHiddenConversationIds(withHiddenId(hidden, 3));
      assert.deepEqual([...readHiddenConversationIds()], [12, 3]);
      storeHiddenConversationIds(withoutHiddenId(new Set([12, 3]), 12));
      assert.deepEqual([...readHiddenConversationIds()], [3]);
    });
  });

  it('ignores malformed, non-array, and non-integer stored values', () => {
    withStorage({ [HIDDEN_CONVERSATIONS_KEY]: '{"ids":[1]}' }, () => {
      assert.deepEqual([...readHiddenConversationIds()], []);
    });
    withStorage({ [HIDDEN_CONVERSATIONS_KEY]: '["1",0,-2,1.5,null,7,7,9]' }, () => {
      assert.deepEqual([...readHiddenConversationIds()], [7, 9]);
    });
    withStorage({ [HIDDEN_CONVERSATIONS_KEY]: 'not json' }, () => {
      assert.deepEqual([...readHiddenConversationIds()], []);
    });
  });

  it('keeps state in memory when storage is unavailable', () => {
    withStorage({ [HIDDEN_CONVERSATIONS_KEY]: '[4]' }, () => {
      const hidden = withHiddenId(readHiddenConversationIds(), 5);
      const broken = {
        getItem: () => { throw new Error('blocked'); },
        setItem: () => { throw new Error('blocked'); }
      };
      (globalThis as { localStorage?: unknown }).localStorage = broken;
      assert.deepEqual([...readHiddenConversationIds()], []);
      storeHiddenConversationIds(hidden);
      assert.deepEqual([...hidden], [4, 5]);
    });
  });
});

describe('hidden conversation filtering', () => {
  const conversations = [
    { id: 1, title: 'Older' },
    { id: 2, title: 'Middle' },
    { id: 3, title: 'Newer' }
  ];

  it('splits conversations into sidebar and hidden lists without mutating the source', () => {
    const hidden = new Set([1, 3]);
    assert.deepEqual(visibleConversations(conversations, hidden).map((c) => c.id), [2]);
    assert.deepEqual(hiddenConversations(conversations, hidden).map((c) => c.id), [1, 3]);
    assert.deepEqual(conversations.map((c) => c.id), [1, 2, 3]);
  });

  it('does not duplicate or drop ids when toggling', () => {
    const hidden = withHiddenId(withHiddenId(new Set(), 2), 2);
    assert.deepEqual([...hidden], [2]);
    assert.deepEqual([...withoutHiddenId(hidden, 99)], [2]);
    assert.deepEqual([...withoutHiddenId(hidden, 2)], []);
  });
});

describe('chat page wiring', () => {
  const page = readFileSync(new URL('../src/routes/chat/+page.svelte', import.meta.url), 'utf8');

  it('opens a context menu on conversation entries to hide individual chats', () => {
    assert.match(page, /<ContextMenu\.Root>/);
    assert.match(page, /<ContextMenu\.Trigger/);
    assert.match(page, /hideConversation\(conversation\.id\)/);
    assert.match(page, /aria-label=\{`Hide \$\{conversation\.title\} from recent chats`\}/);
    assert.match(page, /\{#each sidebarConversations as conversation/);
  });

  it('exposes hidden conversations from Settings in a Sheet with restore actions', () => {
    assert.match(page, /Hidden conversations/);
    assert.match(page, /<Sheet bind:open=\{hiddenConversationsOpen\}/);
    assert.match(page, /unhideConversation\(conversation\.id\)/);
    assert.match(page, /unhideAllConversations/);
    assert.match(page, /hiddenIds = readHiddenConversationIds\(\)/);
    assert.match(page, /void openHiddenConversations\(\)/);
    assert.match(page, /unhideConversation\(conversation\.id\);\s*selectConversation\(conversation\.id\)/);
    assert.match(page, /hiddenIds\.has\(target\.id\)/);
  });
});
