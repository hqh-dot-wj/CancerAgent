import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { effectScope, nextTick, ref } from 'vue';
import { useInterval } from './useInterval';

const PERIOD_MS = 1000;
const THREE_PERIODS = 3;

function setVisibility(state: DocumentVisibilityState): void {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
  document.dispatchEvent(new Event('visibilitychange'));
}

describe('useInterval', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    setVisibility('visible');
  });

  afterEach(() => {
    vi.useRealTimers();
    setVisibility('visible');
  });

  it('calls fn once per period while active', async () => {
    const fn = vi.fn();
    const scope = effectScope();
    scope.run(() => useInterval(fn, PERIOD_MS));
    expect(fn).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(PERIOD_MS * THREE_PERIODS);
    expect(fn).toHaveBeenCalledTimes(THREE_PERIODS);
    scope.stop();
  });

  it('starts and stops with the active flag', async () => {
    const fn = vi.fn();
    const active = ref(false);
    const scope = effectScope();
    scope.run(() => useInterval(fn, PERIOD_MS, { active }));
    await vi.advanceTimersByTimeAsync(PERIOD_MS * 2);
    expect(fn).not.toHaveBeenCalled();

    active.value = true;
    await nextTick();
    await vi.advanceTimersByTimeAsync(PERIOD_MS);
    expect(fn).toHaveBeenCalledTimes(1);

    active.value = false;
    await nextTick();
    await vi.advanceTimersByTimeAsync(PERIOD_MS * 2);
    expect(fn).toHaveBeenCalledTimes(1);
    scope.stop();
  });

  it('pauses while the page is hidden and catches up when it shows again', async () => {
    const fn = vi.fn();
    const scope = effectScope();
    scope.run(() => useInterval(fn, PERIOD_MS));
    setVisibility('hidden');
    await vi.advanceTimersByTimeAsync(PERIOD_MS * 2);
    expect(fn).not.toHaveBeenCalled();

    setVisibility('visible');
    await vi.advanceTimersByTimeAsync(0);
    expect(fn).toHaveBeenCalledTimes(1);
    scope.stop();
  });

  it('skips a period while the previous call is still running', async () => {
    let release: () => void = () => undefined;
    const fn = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          release = resolve;
        }),
    );
    const scope = effectScope();
    scope.run(() => useInterval(fn, PERIOD_MS));
    await vi.advanceTimersByTimeAsync(PERIOD_MS * THREE_PERIODS);
    expect(fn).toHaveBeenCalledTimes(1);

    release();
    await vi.advanceTimersByTimeAsync(PERIOD_MS);
    expect(fn).toHaveBeenCalledTimes(2);
    scope.stop();
  });

  it('keeps polling after a failed call', async () => {
    const fn = vi.fn().mockRejectedValueOnce(new Error('boom')).mockResolvedValue(undefined);
    const scope = effectScope();
    scope.run(() => useInterval(fn, PERIOD_MS));
    await vi.advanceTimersByTimeAsync(PERIOD_MS * 2);
    expect(fn).toHaveBeenCalledTimes(2);
    scope.stop();
  });

  it('stops when its scope is disposed', async () => {
    const fn = vi.fn();
    const scope = effectScope();
    scope.run(() => useInterval(fn, PERIOD_MS));
    scope.stop();
    await vi.advanceTimersByTimeAsync(PERIOD_MS * 2);
    setVisibility('hidden');
    setVisibility('visible');
    await vi.advanceTimersByTimeAsync(0);
    expect(fn).not.toHaveBeenCalled();
  });
});
