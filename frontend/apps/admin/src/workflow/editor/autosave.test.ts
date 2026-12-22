import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createSaveScheduler, SAVE_DELAY_MS, SAVE_MAX_WAIT_MS } from './autosave';

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe('createSaveScheduler', () => {
  it('saves once the edits pause', () => {
    const run = vi.fn();
    const scheduler = createSaveScheduler(run);
    scheduler.touch();
    vi.advanceTimersByTime(SAVE_DELAY_MS - 1);
    scheduler.touch();
    vi.advanceTimersByTime(SAVE_DELAY_MS - 1);
    expect(run).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(run).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(SAVE_MAX_WAIT_MS);
    expect(run).toHaveBeenCalledTimes(1);
  });

  it('saves at least every max wait while edits keep coming', () => {
    const run = vi.fn();
    const scheduler = createSaveScheduler(run);
    const step = SAVE_DELAY_MS / 2;
    for (let elapsed = 0; elapsed < SAVE_MAX_WAIT_MS; elapsed += step) {
      scheduler.touch();
      vi.advanceTimersByTime(step);
    }
    expect(run).toHaveBeenCalledTimes(1);
  });

  it('cancels a pending save', () => {
    const run = vi.fn();
    const scheduler = createSaveScheduler(run);
    scheduler.touch();
    scheduler.cancel();
    vi.advanceTimersByTime(SAVE_MAX_WAIT_MS);
    expect(run).not.toHaveBeenCalled();
  });
});
