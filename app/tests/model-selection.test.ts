import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  MODEL_SELECTION_KEY,
  readStoredModelSelection,
  storeModelSelection
} from '../src/lib/model-selection.ts';

function withLocalStorage(values: Record<string, string>, run: () => void) {
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    value: {
      getItem: (key: string) => values[key] ?? null,
      setItem: (key: string, value: string) => {
        values[key] = value;
      }
    }
  });
  try {
    run();
  } finally {
    if (previous) Object.defineProperty(globalThis, 'localStorage', previous);
    else Reflect.deleteProperty(globalThis, 'localStorage');
  }
}

describe('chat model selection persistence', () => {
  it('round-trips the selected model and thinking level', () => {
    const values: Record<string, string> = {};
    withLocalStorage(values, () => {
      storeModelSelection({ model: 'openrouter:tencent/hy4.1-flash', thinkingLevel: 'off' });
      assert.equal(
        values[MODEL_SELECTION_KEY],
        JSON.stringify({ model: 'openrouter:tencent/hy4.1-flash', thinkingLevel: 'off' })
      );
      assert.deepEqual(readStoredModelSelection(), {
        model: 'openrouter:tencent/hy4.1-flash',
        thinkingLevel: 'off'
      });
    });
  });

  it('ignores missing, malformed, or incomplete storage values', () => {
    const values: Record<string, string> = {};
    withLocalStorage(values, () => {
      assert.equal(readStoredModelSelection(), null);
      values[MODEL_SELECTION_KEY] = '{not json';
      assert.equal(readStoredModelSelection(), null);
      values[MODEL_SELECTION_KEY] = JSON.stringify({ model: 'openai:gpt-4o-mini' });
      assert.equal(readStoredModelSelection(), null);
    });
  });
});
