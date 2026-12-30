// Behavior tests for the plain ChatSession core and the Chat page wiring.
// node --experimental-strip-types --test app/tests/chat-session.test.ts
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  ChatSession,
  HIDDEN_CONVERSATIONS_KEY,
  MODEL_SELECTION_KEY,
  SLASH_COMMANDS,
  activeMentionIndex,
  activeSlashIndex,
  applySkillMention,
  chosenModel,
  composerPopup,
  createChatSessionState,
  filterSkillMentions,
  filterSlashCommands,
  findMention,
  findSlashQuery,
  hiddenConversationList,
  hiddenConversations,
  isBusy,
  mentionOpen,
  mentionSuggestions,
  modelProviders,
  parseSlashCommand,
  readHiddenConversationIds,
  readStoredModelSelection,
  selectionFromLatestAssistantMessage,
  sidebarConversations,
  slashOpen,
  slashQuery,
  slashSuggestions,
  storeHiddenConversationIds,
  storeModelSelection,
  visibleConversations,
  withHiddenId,
  withoutHiddenId,
  type ChatModel,
  type EventSourceLike,
  type Fetcher,
  type StreamEvent
} from '../src/lib/chat/chat-session.ts';

type RequestLog = { url: string; init?: RequestInit; body?: any };

function response(data: unknown, status = 200): Response {
  return { ok: status < 400, status, json: async () => data } as Response;
}

function makeStorage(seed: Record<string, string> = {}) {
  const map = new Map(Object.entries(seed));
  return {
    map,
    getItem: (key: string) => map.get(key) ?? null,
    setItem: (key: string, value: string) => { map.set(key, value); }
  };
}

function makeClock() {
  const timers: Array<{ fn: () => void; ms: number }> = [];
  return {
    timers,
    setTimeoutFn: (fn: () => void, ms: number) => {
      const timer = { fn, ms };
      timers.push(timer);
      return timer;
    },
    clearTimeoutFn: (handle: unknown) => {
      const index = timers.indexOf(handle as (typeof timers)[number]);
      if (index >= 0) timers.splice(index, 1);
    },
    runAll: () => {
      const pending = timers.splice(0);
      for (const timer of pending) timer.fn();
    }
  };
}

class FakeEventSource implements EventSourceLike {
  url: string;
  closed = false;
  onerror: ((event: any) => void) | null = null;
  private listeners = new Map<string, Array<(event: StreamEvent) => void>>();

  constructor(url: string) {
    this.url = url;
  }

  addEventListener(type: string, listener: (event: StreamEvent) => void): void {
    const list = this.listeners.get(type) ?? [];
    list.push(listener);
    this.listeners.set(type, list);
  }

  emit(type: string, data: unknown): void {
    for (const listener of this.listeners.get(type) ?? []) {
      listener({ data: typeof data === 'string' ? data : JSON.stringify(data) });
    }
  }

  emitError(): void {
    this.onerror?.({});
  }

  close(): void {
    this.closed = true;
  }
}

function makeSession(
  handlers: (req: RequestLog) => Response,
  options: {
    storage?: ReturnType<typeof makeStorage> | null;
    clock?: ReturnType<typeof makeClock>;
    sources?: FakeEventSource[];
    requestId?: string;
    onSelect?: (id: number) => void;
    onCompactSuccess?: () => void;
  } = {}
) {
  const log: RequestLog[] = [];
  const storage = options.storage === undefined ? makeStorage() : options.storage;
  const clock = options.clock ?? makeClock();
  const sources = options.sources ?? [];
  const fetcher: Fetcher = async (url, init) => {
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
    const req = { url, init, body };
    log.push(req);
    return handlers(req);
  };
  const session = new ChatSession({
    fetcher,
    storage,
    setTimeoutFn: clock.setTimeoutFn,
    clearTimeoutFn: clock.clearTimeoutFn,
    newRequestId: () => options.requestId ?? 'req-1',
    createEventSource: (url) => {
      const source = new FakeEventSource(url);
      sources.push(source);
      return source;
    },
    onSelect: options.onSelect,
    onCompactSuccess: options.onCompactSuccess
  });
  return { session, log, storage: storage!, clock, sources };
}

const MODELS: ChatModel[] = [
  { provider: 'opencode-go', providerName: 'OpenCode Go', id: 'deepseek-v4.1-flash', name: 'DeepSeek', thinkingLevels: ['off', 'high'] },
  { provider: 'opencode-go', providerName: 'OpenCode Go', id: 'muse-ember-1.1', name: 'Muse Ember', thinkingLevels: ['low', 'high'] },
  { provider: 'openrouter', providerName: 'OpenRouter', id: 'meta/muse-ember-1.1', name: 'Muse OR', thinkingLevels: ['off'] }
];

const CONVERSATIONS = [
  { id: 3, title: 'Newest', updatedAt: 300 },
  { id: 2, title: 'Middle', updatedAt: 200 },
  { id: 1, title: 'Oldest', updatedAt: 100 }
];

function defaultHandlers(req: RequestLog): Response {
  if (req.url === '/api/chat-models') {
    return response({
      models: MODELS,
      defaultModel: { provider: 'opencode-go', modelId: 'deepseek-v4.1-flash' }
    });
  }
  if (req.url === '/api/skills') return response({ skills: [{ name: 'ponytail', description: 'Review', path: 'p', body: '' }] });
  if (req.url === '/api/conversations' && req.init?.method === 'POST') return response({ id: 9 });
  if (req.url === '/api/conversations') return response({ conversations: CONVERSATIONS });
  return response({});
}

/* --------------------------- hidden conversation helpers ------------------ */

describe('hidden conversation persistence', () => {
  it('reads and stores a set of positive integer ids', () => {
    const storage = makeStorage();
    assert.deepEqual([...readHiddenConversationIds(storage)], []);
    const hidden = withHiddenId(new Set(), 12);
    storeHiddenConversationIds(hidden, storage);
    assert.deepEqual([...readHiddenConversationIds(storage)], [12]);
    assert.equal(storage.map.get(HIDDEN_CONVERSATIONS_KEY), '[12]');
    storeHiddenConversationIds(withHiddenId(hidden, 3), storage);
    assert.deepEqual([...readHiddenConversationIds(storage)], [12, 3]);
    storeHiddenConversationIds(withoutHiddenId(new Set([12, 3]), 12), storage);
    assert.deepEqual([...readHiddenConversationIds(storage)], [3]);
  });

  it('ignores malformed, non-array, and non-integer stored values', () => {
    assert.deepEqual([...readHiddenConversationIds(makeStorage({ [HIDDEN_CONVERSATIONS_KEY]: '{"ids":[1]}' }))], []);
    assert.deepEqual(
      [...readHiddenConversationIds(makeStorage({ [HIDDEN_CONVERSATIONS_KEY]: '["1",0,-2,1.5,null,7,7,9]' }))],
      [7, 9]
    );
    assert.deepEqual([...readHiddenConversationIds(makeStorage({ [HIDDEN_CONVERSATIONS_KEY]: 'not json' }))], []);
  });

  it('keeps state in memory when storage is unavailable', () => {
    const broken = {
      getItem: () => { throw new Error('blocked'); },
      setItem: () => { throw new Error('blocked'); }
    };
    assert.deepEqual([...readHiddenConversationIds(broken)], []);
    storeHiddenConversationIds(new Set([4, 5]), broken);
  });

  it('splits conversations into sidebar and hidden lists without mutating the source', () => {
    const conversations = [
      { id: 1, title: 'Older' },
      { id: 2, title: 'Middle' },
      { id: 3, title: 'Newer' }
    ];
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

  it('hides, unhides, and unhides all with persistence and derived lists', () => {
    const storage = makeStorage();
    const { session } = makeSession(defaultHandlers, { storage });
    session.state.conversations = CONVERSATIONS;
    session.loadHiddenConversationIds();

    session.hideConversation(3);
    assert.deepEqual([...session.state.hiddenIds], [3]);
    assert.deepEqual(storage.map.get(HIDDEN_CONVERSATIONS_KEY), '[3]');
    assert.deepEqual(sidebarConversations(session.state).map((c) => c.id), [2, 1]);
    assert.deepEqual(hiddenConversationList(session.state).map((c) => c.id), [3]);

    session.hideConversation(1);
    session.unhideConversation(3);
    assert.deepEqual(sidebarConversations(session.state).map((c) => c.id), [3, 2]);
    assert.deepEqual(hiddenConversationList(session.state).map((c) => c.id), [1]);
    assert.deepEqual([...readHiddenConversationIds(storage)], [1]);

    session.unhideAllConversations();
    assert.deepEqual([...session.state.hiddenIds], []);
    assert.equal(storage.map.get(HIDDEN_CONVERSATIONS_KEY), '[]');
    assert.deepEqual(sidebarConversations(session.state).map((c) => c.id), [3, 2, 1]);
  });
});

/* --------------------------- model selection helpers ---------------------- */

describe('chat model selection persistence', () => {
  it('round-trips the selected model and thinking level', () => {
    const storage = makeStorage();
    storeModelSelection({ model: 'openrouter:tencent/hy4.1-flash', thinkingLevel: 'off' }, storage);
    assert.equal(
      storage.map.get(MODEL_SELECTION_KEY),
      JSON.stringify({ model: 'openrouter:tencent/hy4.1-flash', thinkingLevel: 'off' })
    );
    assert.deepEqual(readStoredModelSelection(storage), {
      model: 'openrouter:tencent/hy4.1-flash',
      thinkingLevel: 'off'
    });
  });

  it('ignores missing, malformed, or incomplete storage values', () => {
    assert.equal(readStoredModelSelection(makeStorage()), null);
    assert.equal(readStoredModelSelection(makeStorage({ [MODEL_SELECTION_KEY]: '{not json' })), null);
    assert.equal(
      readStoredModelSelection(makeStorage({ [MODEL_SELECTION_KEY]: JSON.stringify({ model: 'openai:gpt-4o-mini' }) })),
      null
    );
  });

  it('seeds the picker from the latest assistant message when nothing is stored', () => {
    const choices = [
      { provider: 'opencode-go', id: 'deepseek-v4.1-flash' },
      { provider: 'opencode-go', id: 'muse-ember-1.1' },
      { provider: 'openrouter', id: 'meta/muse-ember-1.1' }
    ];
    // Regression: returning to a page whose last reply came from Muse must
    // not fall back to the server default just because no pick was stored.
    assert.equal(
      selectionFromLatestAssistantMessage(
        [
          { role: 'user', provider: 'opencode-go', model: 'deepseek-v4.1-flash' },
          { role: 'assistant', provider: 'opencode-go', model: 'deepseek-v4.1-flash' },
          { role: 'assistant', provider: 'opencode-go', model: 'muse-ember-1.1' }
        ],
        choices
      ),
      'opencode-go:muse-ember-1.1'
    );
    // A stale newest model (no longer offered) falls back to an earlier reply.
    assert.equal(
      selectionFromLatestAssistantMessage(
        [
          { role: 'assistant', provider: 'openrouter', model: 'meta/muse-ember-1.1' },
          { role: 'assistant', provider: 'opencode-go', model: 'retired-model' }
        ],
        choices
      ),
      'openrouter:meta/muse-ember-1.1'
    );
    // Provider disambiguates, and an ambiguous provider-less id is skipped.
    const ambiguous = [
      { provider: 'a', id: 'same-id' },
      { provider: 'b', id: 'same-id' }
    ];
    assert.equal(
      selectionFromLatestAssistantMessage([{ role: 'assistant', provider: 'b', model: 'same-id' }], ambiguous),
      'b:same-id'
    );
    assert.equal(selectionFromLatestAssistantMessage([{ role: 'assistant', model: 'same-id' }], ambiguous), null);
    assert.equal(selectionFromLatestAssistantMessage([], choices), null);
    assert.equal(
      selectionFromLatestAssistantMessage([{ role: 'user', model: 'muse-ember-1.1' }], choices),
      null
    );
  });
});

/* -------------------------------- bootstrap ------------------------------- */

describe('ChatSession bootstrap', () => {
  it('selects the stored conversation, loads models/skills, and connects its stream', async () => {
    const onSelect: number[] = [];
    const { session, sources, storage } = makeSession(defaultHandlers, {
      storage: makeStorage({ 'agent.selectedConversation': '2' }),
      onSelect: (id) => onSelect.push(id)
    });
    await session.bootstrap();
    assert.equal(session.state.loading, false);
    assert.equal(session.state.selectedId, 2);
    assert.deepEqual(onSelect, [2]);
    assert.equal(storage.map.get('agent.selectedConversation'), '2');
    assert.equal(session.state.chatModels.length, 3);
    assert.equal(session.state.selectedModel, 'opencode-go:deepseek-v4.1-flash');
    assert.equal(session.state.thinkingLevel, 'high');
    assert.equal(session.state.skills.length, 1);
    assert.equal(sources.length, 1);
    assert.equal(sources[0]!.url, '/api/conversations/2/stream');
  });

  it('falls back to the latest conversation when no stored selection exists', async () => {
    const { session, storage } = makeSession(defaultHandlers);
    await session.bootstrap();
    assert.equal(session.state.selectedId, 3);
    assert.equal(storage.map.get('agent.selectedConversation'), '3');
  });

  it('creates a conversation when none exist', async () => {
    const requests: RequestLog[] = [];
    const { session, storage } = makeSession((req) => {
      requests.push(req);
      if (req.url === '/api/conversations' && req.init?.method === 'POST') return response({ id: 9 });
      if (req.url === '/api/conversations') return response({ conversations: [] });
      return defaultHandlers(req);
    });
    await session.bootstrap();
    assert.equal(session.state.selectedId, 9);
    assert.equal(storage.map.get('agent.selectedConversation'), '9');
    assert.ok(requests.some((r) => r.url === '/api/conversations' && r.init?.method === 'POST'));
  });

  it('unhides the selected conversation when opening a hidden chat', async () => {
    const storage = makeStorage({
      'agent.selectedConversation': '2',
      [HIDDEN_CONVERSATIONS_KEY]: '[2,1]'
    });
    const { session } = makeSession(defaultHandlers, { storage });
    session.loadHiddenConversationIds();
    await session.bootstrap();
    assert.equal(session.state.selectedId, 2);
    assert.deepEqual([...session.state.hiddenIds], [1]);
    assert.deepEqual([...readHiddenConversationIds(storage)], [1]);
    assert.deepEqual(sidebarConversations(session.state).map((c) => c.id), [3, 2]);
  });
});

/* --------------------------- model load & change -------------------------- */

describe('ChatSession model selection', () => {
  it('applies a compatible stored model and thinking level', async () => {
    const storage = makeStorage({
      [MODEL_SELECTION_KEY]: JSON.stringify({ model: 'opencode-go:deepseek-v4.1-flash', thinkingLevel: 'off' })
    });
    const { session } = makeSession(defaultHandlers, { storage });
    await session.loadChatModels();
    assert.equal(session.state.selectedModel, 'opencode-go:deepseek-v4.1-flash');
    assert.equal(session.state.thinkingLevel, 'off');
    assert.equal(modelProviders(session.state)[0]?.[0], 'opencode-go');
    assert.equal(chosenModel(session.state)?.name, 'DeepSeek');
  });

  it('falls back to high or the first thinking level when stored one is incompatible', async () => {
    const storage = makeStorage({
      [MODEL_SELECTION_KEY]: JSON.stringify({ model: 'openrouter:meta/muse-ember-1.1', thinkingLevel: 'high' })
    });
    const { session } = makeSession(defaultHandlers, { storage });
    await session.loadChatModels();
    assert.equal(session.state.thinkingLevel, 'off');
  });

  it('seeds from the latest assistant reply once and persists the pick', async () => {
    const storage = makeStorage();
    const { session } = makeSession(defaultHandlers, { storage });
    await session.loadChatModels();
    assert.equal(session.state.selectedModel, 'opencode-go:deepseek-v4.1-flash');
    assert.equal(session.state.thinkingLevel, 'high');

    session.seedModelSelectionFromView({
      conversation: { id: 2 },
      entries: [
        { id: 1, conversationId: 2, kind: 'message', model: [{ role: 'assistant', provider: 'opencode-go', model: 'muse-ember-1.1' }] }
      ],
      docs: {}
    });
    assert.equal(session.state.selectedModel, 'opencode-go:muse-ember-1.1');
    assert.deepEqual(readStoredModelSelection(storage), {
      model: 'opencode-go:muse-ember-1.1',
      thinkingLevel: 'high'
    });

    // Seeding runs at most once, even when a different view arrives.
    session.seedModelSelectionFromView({
      conversation: { id: 3 },
      entries: [
        { id: 2, conversationId: 3, kind: 'message', model: [{ role: 'assistant', provider: 'openrouter', model: 'meta/muse-ember-1.1' }] }
      ],
      docs: {}
    });
    assert.equal(session.state.selectedModel, 'opencode-go:muse-ember-1.1');
  });

  it('adjusts thinking compatibility and persists on model/thinking changes', async () => {
    const storage = makeStorage();
    const { session } = makeSession(defaultHandlers, { storage });
    await session.loadChatModels();

    session.changeModel('openrouter:meta/muse-ember-1.1');
    assert.equal(session.state.thinkingLevel, 'off');
    assert.deepEqual(readStoredModelSelection(storage), {
      model: 'openrouter:meta/muse-ember-1.1',
      thinkingLevel: 'off'
    });

    session.changeThinkingLevel('high');
    assert.equal(session.state.thinkingLevel, 'high');
    assert.deepEqual(readStoredModelSelection(storage), {
      model: 'openrouter:meta/muse-ember-1.1',
      thinkingLevel: 'high'
    });
  });

  it('records a load error without throwing', async () => {
    const { session } = makeSession(() => response({ error: 'models offline' }, 500));
    await session.loadChatModels();
    assert.equal(session.state.errorMessage, 'models offline');
  });
});

/* --------------------------- stream lifecycle ----------------------------- */

describe('ChatSession SSE stream', () => {
  it('handles snapshot, update, stream_error, and onerror events', () => {
    const { session, sources } = makeSession(defaultHandlers);
    session.selectConversation(3);
    const source = sources[0]!;
    assert.equal(source.url, '/api/conversations/3/stream');

    source.emit('snapshot', { value: { conversation: { id: 3 }, entries: [], docs: {} } });
    assert.equal(session.state.view?.conversation.id, 3);
    assert.equal(session.state.streamError, '');

    source.emit('update', { value: { conversation: { id: 3 }, entries: [{ id: 7 }], docs: {} } });
    assert.equal(session.state.view?.entries[0]?.id, 7);

    source.emit('stream_error', { error: 'stream broke' });
    assert.equal(session.state.streamError, 'stream broke');
    source.emit('stream_error', 'not json');
    assert.equal(session.state.streamError, 'Stream error');

    source.emit('update', { value: { conversation: { id: 3 }, entries: [], docs: {} } });
    assert.equal(session.state.streamError, '');

    source.emitError();
    assert.equal(session.state.streamError, 'Connection interrupted — reconnecting…');
  });

  it('closes the old stream on selection change and ignores stale events', () => {
    const { session, sources } = makeSession(defaultHandlers);
    session.selectConversation(3);
    const first = sources[0]!;
    session.selectConversation(2);
    const second = sources[1]!;
    assert.equal(first.closed, true);
    assert.equal(second.url, '/api/conversations/2/stream');

    first.emit('snapshot', { value: { conversation: { id: 3 }, entries: [], docs: {} } });
    first.emit('stream_error', { error: 'old stream error' });
    first.emitError();
    assert.equal(session.state.view, null);
    assert.equal(session.state.streamError, '');

    second.emit('snapshot', { value: { conversation: { id: 2 }, entries: [], docs: {} } });
    assert.equal((session.state.view as { conversation: { id: number } } | null)?.conversation.id, 2);
  });

  it('closes the stream on destroy and ignores later errors', () => {
    const { session, sources } = makeSession(defaultHandlers);
    session.selectConversation(3);
    const source = sources[0]!;
    session.destroy();
    assert.equal(source.closed, true);
    source.emit('stream_error', { error: 'late' });
    source.emitError();
    assert.equal(session.state.streamError, '');
  });
});

/* ------------------------- send / abort / compact / fork ------------------- */

describe('ChatSession turn actions', () => {
  async function readySession(options: Parameters<typeof makeSession>[1] = {}) {
    const harness = makeSession(defaultHandlers, options);
    await harness.session.bootstrap();
    return harness;
  }

  it('sends the selected model, thinking level, and requestId, then resets the composer', async () => {
    const { session, log, clock } = await readySession({ requestId: 'uuid-42' });
    session.state.draft = '  hello world  ';
    session.state.mention = { start: 0, end: 5, query: 'hel' };
    session.state.slashIndex = 2;

    const outcome = await session.sendMessage();
    assert.deepEqual(outcome, { sent: true });
    const send = log.find((r) => r.url.endsWith('/messages'));
    assert.equal(send?.init?.method, 'POST');
    assert.deepEqual(send?.body, {
      content: 'hello world',
      model: { provider: 'opencode-go', id: 'deepseek-v4.1-flash' },
      thinkingLevel: 'high',
      requestId: 'uuid-42'
    });
    assert.equal(session.state.draft, '');
    assert.equal(session.state.mention, null);
    assert.equal(session.state.mentionIndex, 0);
    assert.equal(session.state.mentionDismissed, false);
    assert.equal(session.state.slashIndex, 0);
    assert.equal(session.state.slashDismissed, false);
    assert.equal(session.state.sending, false);

    // Post-send list refresh is deferred by 800ms.
    assert.equal(clock.timers.length, 1);
    assert.equal(clock.timers[0]?.ms, 800);
    const before = log.length;
    clock.runAll();
    assert.ok(log.slice(before).some((r) => r.url === '/api/conversations'));
  });

  it('guards empty, busy, sending, missing model, and missing thinking level', async () => {
    const { session, log } = await readySession();
    session.state.draft = '   ';
    assert.deepEqual(await session.sendMessage(), { sent: false });
    assert.equal(log.some((r) => r.url.endsWith('/messages')), false);

    session.state.draft = 'hello';
    session.state.sending = true;
    assert.deepEqual(await session.sendMessage(), { sent: false });
    session.state.sending = false;

    session.state.view = {
      conversation: { id: 3 },
      docs: { 'pi.live': { run: { id: 1 } } },
      entries: []
    };
    assert.equal(isBusy(session.state), true);
    assert.deepEqual(await session.sendMessage(), { sent: false });
    session.state.view = null;

    session.state.selectedModel = '';
    assert.deepEqual(await session.sendMessage(), { sent: false });
    session.state.selectedModel = 'opencode-go:deepseek-v4.1-flash';
    session.state.thinkingLevel = '';
    assert.deepEqual(await session.sendMessage(), { sent: false });
    assert.equal(session.state.draft, 'hello');
    assert.equal(log.some((r) => r.url.endsWith('/messages')), false);
  });

  it('preserves the draft and reports an error when sending fails', async () => {
    const { session } = makeSession((req) =>
      req.url.endsWith('/messages') ? response({ error: 'send failed' }, 400) : defaultHandlers(req)
    );
    await session.bootstrap();
    session.state.draft = 'keep me';
    assert.deepEqual(await session.sendMessage(), { sent: false });
    assert.equal(session.state.errorMessage, 'send failed');
    assert.equal(session.state.draft, 'keep me');
    assert.equal(session.state.sending, false);
  });

  it('aborts and compacts through the selected conversation', async () => {
    const onCompactSuccess: boolean[] = [];
    const { session, log } = await readySession({ onCompactSuccess: () => onCompactSuccess.push(true) });
    await session.abortRun();
    assert.ok(log.some((r) => r.url === '/api/conversations/3/abort' && r.init?.method === 'POST'));

    assert.equal(await session.compactNow(), true);
    assert.ok(log.some((r) => r.url === '/api/conversations/3/compact' && r.init?.method === 'POST'));
    assert.deepEqual(onCompactSuccess, [true]);
  });

  it('forks from the chosen entry id and guards concurrent forks', async () => {
    const { session, log } = await readySession();
    const initialCount = log.length;
    session.state.selectedId = null;
    await session.forkConversation(42);
    assert.equal(log.length, initialCount);

    // Resolve fork asynchronously so the guard can be observed while in flight.
    let resolveFork!: (value: Response) => void;
    const { session: forkSession, log: forkLog } = makeSession((req) => {
      if (req.url.endsWith('/fork')) {
        return new Promise<Response>((resolve) => { resolveFork = resolve; }) as unknown as Response;
      }
      return defaultHandlers(req);
    });
    await forkSession.bootstrap();
    const pending = forkSession.forkConversation(42);
    assert.equal(forkSession.state.forking, true);
    await forkSession.forkConversation(99);
    resolveFork(response({ id: 9 }));
    await pending;
    assert.equal(forkSession.state.forking, false);
    assert.equal(forkSession.state.selectedId, 9);
    assert.deepEqual(forkLog.find((r) => r.url.endsWith('/fork'))?.body, { at: 42 });
    assert.equal(forkLog.filter((r) => r.url.endsWith('/fork')).length, 1);
  });
});

/* ----------------------------- slash commands ----------------------------- */

describe('slash commands', () => {
  it('finds a command query only when the draft is a slash token', () => {
    assert.deepEqual(findSlashQuery('/'), { query: '' });
    assert.deepEqual(findSlashQuery('/co'), { query: 'co' });
    assert.equal(findSlashQuery('/compact now'), null);
    assert.equal(findSlashQuery(' /co'), null);
    assert.equal(findSlashQuery('hello /co'), null);
    assert.equal(findSlashQuery('/co\n'), null);
  });

  it('ranks name prefixes before substring matches', () => {
    assert.deepEqual(filterSlashCommands('co').map((command) => command.name), ['compact']);
    assert.deepEqual(filterSlashCommands('m').map((command) => command.name), ['model', 'compact']);
    assert.deepEqual(filterSlashCommands('').map((command) => command.name), SLASH_COMMANDS.map((command) => command.name));
    assert.deepEqual(filterSlashCommands('picker'), []);
  });

  it('parses exact commands and leaves unknown or escaped input alone', () => {
    assert.deepEqual(parseSlashCommand('/compact'), { name: 'compact', args: '' });
    assert.deepEqual(parseSlashCommand('/compact   '), { name: 'compact', args: '' });
    assert.deepEqual(parseSlashCommand('/help me'), { name: 'help', args: 'me' });
    assert.equal(parseSlashCommand(' /compact'), null);
    assert.equal(parseSlashCommand('/'), null);
    assert.deepEqual(parseSlashCommand('/what now'), { name: 'what', args: 'now' });
  });

  it('validates arguments and returns typed UI actions for model and help', async () => {
    const { session, log } = makeSession(defaultHandlers);
    await session.bootstrap();
    const help = SLASH_COMMANDS.find((c) => c.name === 'help')!;
    const model = SLASH_COMMANDS.find((c) => c.name === 'model')!;

    session.state.draft = '/help extra';
    assert.deepEqual(await session.runSlashCommand(help, 'extra'), {
      action: { type: 'none' },
      focusComposer: false
    });
    assert.equal(session.state.errorMessage, '/help does not take arguments.');
    assert.equal(session.state.draft, '/help extra');

    assert.deepEqual(await session.runSlashCommand(help), {
      action: { type: 'help' },
      focusComposer: false
    });
    assert.deepEqual(await session.runSlashCommand(model), {
      action: { type: 'model-menu' },
      focusComposer: false
    });
    assert.equal(session.state.draft, '');
    assert.equal(session.state.slashDismissed, true);

    session.state.selectedModel = '';
    assert.deepEqual(await session.runSlashCommand(model), {
      action: { type: 'none' },
      focusComposer: false
    });
    assert.equal(session.state.errorMessage, 'No models available.');
    assert.equal(log.some((r) => r.url.endsWith('/messages')), false);
  });

  it('runs new, compact, and stop commands through session methods', async () => {
    const { session, log } = makeSession(defaultHandlers);
    await session.bootstrap();
    const byName = (name: string) => SLASH_COMMANDS.find((c) => c.name === name)!;

    assert.deepEqual(await session.runSlashCommand(byName('new')), {
      action: { type: 'none' },
      focusComposer: true
    });
    assert.ok(log.some((r) => r.url === '/api/conversations' && r.init?.method === 'POST'));

    assert.deepEqual(await session.runSlashCommand(byName('compact')), {
      action: { type: 'none' },
      focusComposer: true
    });
    assert.ok(log.some((r) => r.url.endsWith('/compact')));

    // Stop only calls abort when a run is active.
    const stops = log.filter((r) => r.url.endsWith('/abort')).length;
    assert.deepEqual(await session.runSlashCommand(byName('stop')), {
      action: { type: 'none' },
      focusComposer: true
    });
    assert.equal(log.filter((r) => r.url.endsWith('/abort')).length, stops);

    session.state.view = {
      conversation: { id: session.state.selectedId! },
      docs: { 'pi.live': { run: { id: 1 } } },
      entries: []
    };
    await session.runSlashCommand(byName('stop'));
    assert.equal(log.filter((r) => r.url.endsWith('/abort')).length, stops + 1);
  });

  it('routes slash commands entered in sendMessage instead of posting a message', async () => {
    const { session, log } = makeSession(defaultHandlers);
    await session.bootstrap();
    session.state.draft = '/help';
    const outcome = await session.sendMessage();
    assert.deepEqual(outcome, { sent: false, slash: { action: { type: 'help' }, focusComposer: false } });
    assert.equal(log.some((r) => r.url.endsWith('/messages')), false);
  });
});

/* ---------------------- mention & composer suggestions -------------------- */

describe('skill mention autocomplete', () => {
  it('finds an @token at the caret and ignores emails or unfinished context', () => {
    assert.deepEqual(findMention('use the @po skill', 11), { start: 8, end: 11, query: 'po' });
    assert.deepEqual(findMention('@', 1), { start: 0, end: 1, query: '' });
    assert.deepEqual(findMention('use @po then', 7), { start: 4, end: 7, query: 'po' });
    assert.equal(findMention('mail me@example.com', 12), null);
    assert.equal(findMention('plain text', 10), null);
  });

  it('ranks name prefixes ahead of substring and description matches', () => {
    const skills = [
      { name: 'summarize-yt', description: 'Summarize YouTube videos' },
      { name: 'review', description: 'Review code like ponytail' },
      { name: 'ponytail', description: 'Lazy senior dev mode' },
      { name: 'example-skill', description: 'Example' }
    ];
    assert.deepEqual(filterSkillMentions(skills, 'po').map((skill) => skill.name), ['ponytail', 'review']);
    assert.deepEqual(filterSkillMentions(skills, 'REV').map((skill) => skill.name), ['review']);
    assert.deepEqual(filterSkillMentions(skills, '').map((skill) => skill.name), [
      'summarize-yt',
      'review',
      'ponytail',
      'example-skill'
    ]);
  });

  it('completes the token in place and appends a space only at the end', () => {
    const inline = findMention('use the @po skill to review abc.py', 11)!;
    assert.deepEqual(applySkillMention('use the @po skill to review abc.py', inline, 'ponytail'), {
      value: 'use the @ponytail skill to review abc.py',
      caret: 17
    });

    const atEnd = findMention('@po', 3)!;
    assert.deepEqual(applySkillMention('@po', atEnd, 'ponytail'), {
      value: '@ponytail ',
      caret: 10
    });
  });
});

describe('ChatSession composer suggestions', () => {
  function composerSession() {
    const { session } = makeSession(defaultHandlers);
    session.state.skills = [
      { name: 'ponytail', description: 'Lazy senior dev mode', path: 'ponytail/SKILL.md', body: '' },
      { name: 'review', description: 'Review code like ponytail', path: 'review/SKILL.md', body: '' }
    ];
    return session;
  }

  it('updates, cycles, dismisses, and applies @skill suggestions', () => {
    const session = composerSession();
    session.onComposerInput('use @po', 7);
    assert.deepEqual(session.state.mention, { start: 4, end: 7, query: 'po' });
    assert.deepEqual(mentionSuggestions(session.state).map((s) => s.name), ['ponytail', 'review']);
    assert.equal(mentionOpen(session.state), true);
    assert.deepEqual(composerPopup(session.state), {
      id: 'skill-mention-listbox',
      option: 'skill-mention-0'
    });

    session.cycleMention(1);
    assert.equal(activeMentionIndex(session.state), 1);
    session.cycleMention(1);
    assert.equal(activeMentionIndex(session.state), 0);
    session.cycleMention(-1);
    assert.equal(activeMentionIndex(session.state), 1);

    const result = session.selectMention('use @po', session.state.skills[0]);
    assert.deepEqual(result, { value: 'use @ponytail ', caret: 14 });
    assert.equal(session.state.draft, 'use @ponytail ');
    assert.equal(session.state.mention, null);
    assert.equal(mentionOpen(session.state), false);

    // Keyboard navigation keys refresh the mention without resetting the index
    // when the query is unchanged, but do not revive a dismissed popup.
    session.onComposerInput('@p', 2);
    session.cycleMention(1);
    session.onComposerKeyup('ArrowLeft', '@p', 2);
    assert.equal(activeMentionIndex(session.state), 1);
    session.onComposerKeyup('ArrowRight', '@po', 3);
    assert.equal(activeMentionIndex(session.state), 0);
    session.dismissMention();
    session.onComposerKeyup('ArrowRight', '@p', 2);
    assert.equal(mentionOpen(session.state), false);

    session.onComposerInput('@p', 2);
    session.onComposerBlur();
    assert.equal(mentionOpen(session.state), false);
  });

  it('filters, cycles, completes, and applies slash suggestions', () => {
    const session = composerSession();
    session.onComposerInput('/m', 2);
    assert.deepEqual(slashQuery(session.state), { query: 'm' });
    assert.deepEqual(slashSuggestions(session.state).map((c) => c.name), ['model', 'compact']);
    assert.equal(slashOpen(session.state), true);
    assert.equal(activeSlashIndex(session.state), 0);
    assert.deepEqual(composerPopup(session.state), {
      id: 'slash-command-listbox',
      option: 'slash-command-0'
    });

    session.cycleSlash(1);
    assert.equal(activeSlashIndex(session.state), 1);
    session.cycleSlash(1);
    assert.equal(activeSlashIndex(session.state), 0);
    session.setSlashIndex(1);
    assert.equal(activeSlashIndex(session.state), 1);

    const completed = session.completeSlashCommand(SLASH_COMMANDS[0]!);
    assert.deepEqual(completed, { value: '/new', caret: 4 });
    assert.equal(session.state.draft, '/new');
    assert.equal(session.state.slashDismissed, true);
    assert.equal(slashOpen(session.state), false);

    session.onComposerInput('/c', 2);
    session.onComposerBlur();
    assert.equal(slashOpen(session.state), false);

    session.useSuggestion('Inspect capabilities');
    assert.equal(session.state.draft, 'Inspect capabilities');
    assert.equal(session.state.slashDismissed, false);
    assert.equal(session.state.slashIndex, 0);
    assert.equal(session.state.mention, null);
  });
});

/* --------------------------- page wiring smoke ---------------------------- */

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
    assert.match(page, /Hidden chats/);
    assert.match(page, /<Sheet bind:open=\{hiddenConversationsOpen\}/);
    assert.match(page, /unhideConversation\(conversation\.id\)/);
    assert.match(page, /unhideAllConversations/);
    assert.match(page, /chat\.loadHiddenConversationIds\(\)/);
    assert.match(page, /void openHiddenConversations\(\)/);
    assert.match(page, /unhideConversation\(conversation\.id\);\s*selectConversation\(conversation\.id\)/);
  });

  it('centers the collapsed sidebar icon and uses a dropdown for Appearance', () => {
    assert.match(page, /group-data-\[collapsible=icon\]:justify-center/);
    assert.match(page, /group-data-\[collapsible=icon\]:hidden/);
    assert.match(page, /<Select\.Root type="single" items=\{themeOptions\}/);
    assert.match(page, /aria-label="Appearance"/);
  });

  it('lets the composer textarea auto-size with field-sizing', () => {
    const textarea = readFileSync(new URL('../src/lib/components/ui/textarea/textarea.svelte', import.meta.url), 'utf8');
    assert.match(textarea, /field-sizing-content/);
    assert.match(page, /rows=\{1\}\s+class="flex-none max-h-60/);
  });
});
