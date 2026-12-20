import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { effectScope } from 'vue';
import { INPUT_DEBOUNCE_MS, useDebounced } from './useDebounced';

describe('useDebounced', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('commits the last value after a pause', () => {
    const commit = vi.fn();
    const actor = useDebounced(commit, 400);

    actor.schedule('张');
    vi.advanceTimersByTime(300);
    actor.schedule('张三');
    vi.advanceTimersByTime(399);
    expect(commit).not.toHaveBeenCalled();

    vi.advanceTimersByTime(1);
    expect(commit).toHaveBeenCalledExactlyOnceWith('张三');
  });

  it('waits the shared input delay by default', () => {
    const commit = vi.fn<() => void>();
    const search = useDebounced(commit);

    search.schedule();
    vi.advanceTimersByTime(INPUT_DEBOUNCE_MS - 1);
    expect(commit).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(commit).toHaveBeenCalledTimes(1);
  });

  it('commits at once on flush and drops the pending value', () => {
    const commit = vi.fn();
    const actor = useDebounced(commit, 400);

    actor.schedule('张');
    actor.flush('张三');
    vi.advanceTimersByTime(1000);
    expect(commit).toHaveBeenCalledExactlyOnceWith('张三');
  });

  it('drops the pending value on cancel', () => {
    const commit = vi.fn<() => void>();
    const search = useDebounced(commit);

    search.schedule();
    search.cancel();
    vi.advanceTimersByTime(1000);
    expect(commit).not.toHaveBeenCalled();
  });

  it('stops when its component goes away', () => {
    const commit = vi.fn();
    const scope = effectScope();
    const actor = scope.run(() => useDebounced(commit, 400));

    actor?.schedule('张三');
    scope.stop();
    vi.advanceTimersByTime(1000);
    expect(commit).not.toHaveBeenCalled();
  });
});
