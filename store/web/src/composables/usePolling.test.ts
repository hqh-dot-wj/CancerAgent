import { flushPromises } from '@vue/test-utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { effectScope, type EffectScope, ref } from 'vue';
import { usePolling } from './usePolling';

const INTERVAL = 1_000;

let scope: EffectScope;

function setVisibility(state: DocumentVisibilityState): void {
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue(state);
  document.dispatchEvent(new Event('visibilitychange'));
}

async function pass(ms: number): Promise<void> {
  await vi.advanceTimersByTimeAsync(ms);
}

function start(fn: () => Promise<unknown>, active = ref(true)) {
  scope.run(() => usePolling(fn, active, INTERVAL));
  return active;
}

beforeEach(() => {
  vi.useFakeTimers();
  scope = effectScope();
});

afterEach(() => {
  scope.stop();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe('usePolling', () => {
  it('隔一段时间查一次，开始时不马上查', async () => {
    const fn = vi.fn(() => Promise.resolve());
    start(fn);
    await pass(INTERVAL - 1);
    expect(fn).not.toHaveBeenCalled();
    await pass(1);
    expect(fn).toHaveBeenCalledTimes(1);
    await pass(INTERVAL * 2);
    expect(fn).toHaveBeenCalledTimes(3);
  });

  it('状态定下来（active 变假）就停，又变真时重新开始', async () => {
    const fn = vi.fn(() => Promise.resolve());
    const active = start(fn, ref(false));
    await pass(INTERVAL * 3);
    expect(fn).not.toHaveBeenCalled();
    active.value = true;
    await flushPromises();
    await pass(INTERVAL);
    expect(fn).toHaveBeenCalledTimes(1);
    active.value = false;
    await flushPromises();
    await pass(INTERVAL * 3);
    expect(fn).toHaveBeenCalledTimes(1);
  });

  it('标签页不可见时停，重新可见马上补一次，然后照常', async () => {
    const fn = vi.fn(() => Promise.resolve());
    start(fn);
    setVisibility('hidden');
    await pass(INTERVAL * 3);
    expect(fn).not.toHaveBeenCalled();
    setVisibility('visible');
    expect(fn).toHaveBeenCalledTimes(1);
    await pass(INTERVAL);
    expect(fn).toHaveBeenCalledTimes(2);
  });

  it('不需要轮询时，切回标签页也不查', async () => {
    const fn = vi.fn(() => Promise.resolve());
    start(fn, ref(false));
    setVisibility('hidden');
    setVisibility('visible');
    await pass(INTERVAL);
    expect(fn).not.toHaveBeenCalled();
  });

  it('离开页面以后停，切回标签页也不再查', async () => {
    const fn = vi.fn(() => Promise.resolve());
    start(fn);
    scope.stop();
    await pass(INTERVAL * 3);
    setVisibility('visible');
    expect(fn).not.toHaveBeenCalled();
    expect(vi.getTimerCount()).toBe(0);
  });

  it('上一次还没回来就跳过，不会越积越多', async () => {
    let finish = (): void => undefined;
    const fn = vi.fn(() => new Promise<void>((resolve) => (finish = resolve)));
    start(fn);
    await pass(INTERVAL * 5);
    expect(fn).toHaveBeenCalledTimes(1);
    finish();
    await pass(INTERVAL);
    expect(fn).toHaveBeenCalledTimes(2);
  });

  it('一次失败不影响下一次', async () => {
    const fn = vi.fn(() => Promise.reject(new Error('test')));
    start(fn);
    await pass(INTERVAL * 2);
    expect(fn).toHaveBeenCalledTimes(2);
  });
});
