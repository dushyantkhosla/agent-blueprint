import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createHarnessStatus } from '../src/lib/server/agent/harness-status.ts';

describe('harnessStatus', () => {
  it('reports no error before the harness closes', () => {
    const status = createHarnessStatus();
    assert.equal(status.closedError(), undefined);
  });

  it('reports a failed close with the underlying error message', () => {
    const status = createHarnessStatus();
    status.markClosed({ kind: 'failed', error: new Error('storage corrupted') });
    assert.match(status.closedError() ?? '', /Harness failed and closed: storage corrupted/);
  });

  it('reports a non-failed close', () => {
    const status = createHarnessStatus();
    status.markClosed({ kind: 'stopped' });
    assert.equal(status.closedError(), 'Harness closed (stopped).');
  });

  it('keeps the first close event', () => {
    const status = createHarnessStatus();
    status.markClosed({ kind: 'failed', error: new Error('first') });
    status.markClosed({ kind: 'stopped' });
    assert.match(status.closedError() ?? '', /first/);
  });
});
