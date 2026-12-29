export type HarnessCloseEnd = { kind: string; error?: unknown };

export type HarnessStatus = {
  /** Record the Harness's close event. The first event wins. */
  markClosed(end: HarnessCloseEnd): void;
  /** Human-readable reason the Harness is no longer usable, once it has closed. */
  closedError(): string | undefined;
};

function formatCloseError(end: HarnessCloseEnd): string {
  if (end.kind === 'failed') {
    const detail = end.error instanceof Error ? end.error.message : String(end.error ?? 'unknown error');
    return `Harness failed and closed: ${detail}`;
  }
  return `Harness closed (${end.kind}).`;
}

/**
 * Tracks whether the opened Harness is still alive. Health checks must consult
 * this: getRuntime() keeps returning the cached runtime after the harness closes.
 */
export function createHarnessStatus(): HarnessStatus {
  let end: HarnessCloseEnd | undefined;
  return {
    markClosed(next) {
      if (end === undefined) end = next;
    },
    closedError() {
      return end === undefined ? undefined : formatCloseError(end);
    }
  };
}

export const harnessStatus = createHarnessStatus();
