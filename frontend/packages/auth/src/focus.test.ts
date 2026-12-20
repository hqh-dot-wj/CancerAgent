import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FOCUS_REFRESH_INTERVAL_MS, installFocusRefresh } from './focus';
import { defineSessionStore } from './session';
import { fakeApi, makeMe } from './test-utils';

describe('installFocusRefresh', () => {
  let uninstall: (() => void) | undefined;

  beforeEach(() => {
    setActivePinia(createPinia());
    vi.useFakeTimers();
  });

  afterEach(() => {
    uninstall?.();
    uninstall = undefined;
    vi.useRealTimers();
  });

  async function setup(signedIn = true) {
    const { api } = fakeApi(signedIn ? makeMe() : null);
    const session = defineSessionStore(api)();
    await session.fetchMe();
    uninstall = installFocusRefresh(() => session);
    return { api, session };
  }

  it('refreshes /me on focus, throttled', async () => {
    const { api } = await setup();
    expect(api.me).toHaveBeenCalledTimes(1);

    window.dispatchEvent(new Event('focus'));
    await vi.runAllTimersAsync();
    expect(api.me).toHaveBeenCalledTimes(1);

    vi.advanceTimersByTime(FOCUS_REFRESH_INTERVAL_MS);
    window.dispatchEvent(new Event('focus'));
    document.dispatchEvent(new Event('visibilitychange'));
    await vi.runAllTimersAsync();
    expect(api.me).toHaveBeenCalledTimes(2);
  });

  it('does nothing when signed out', async () => {
    const { api } = await setup(false);
    vi.advanceTimersByTime(FOCUS_REFRESH_INTERVAL_MS);
    window.dispatchEvent(new Event('focus'));
    await vi.runAllTimersAsync();
    expect(api.me).toHaveBeenCalledTimes(1);
  });

  it('stops listening after uninstall', async () => {
    const { api } = await setup();
    uninstall?.();
    uninstall = undefined;
    vi.advanceTimersByTime(FOCUS_REFRESH_INTERVAL_MS);
    window.dispatchEvent(new Event('focus'));
    await vi.runAllTimersAsync();
    expect(api.me).toHaveBeenCalledTimes(1);
  });
});
