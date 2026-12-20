import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DEFAULT_REFRESH_INTERVAL_MS, defineSessionStore } from './session';
import { deferred, fakeApi, makeMe } from './test-utils';
import type { SessionMe } from './types';

function setup(initial: SessionMe | null = null) {
  const { api, state } = fakeApi(initial);
  const useSessionStore = defineSessionStore(api);
  return { api, state, session: useSessionStore() };
}

describe('defineSessionStore', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('starts empty and unloaded', () => {
    const { session } = setup();
    expect(session.me).toBeNull();
    expect(session.loaded).toBe(false);
    expect(session.isAuthenticated).toBe(false);
    expect(session.permissions.size).toBe(0);
    expect(session.has('iam.user.read')).toBe(false);
  });

  it('fetchMe loads the session and derives state', async () => {
    const me = makeMe({ permissions: ['iam.user.read', 'audit.log.read'] });
    const { session } = setup(me);

    await expect(session.fetchMe()).resolves.toEqual(me);
    expect(session.loaded).toBe(true);
    expect(session.isAuthenticated).toBe(true);
    expect(session.isSuperAdmin).toBe(false);
    expect(session.mustChangePassword).toBe(false);
    expect([...session.permissions]).toEqual(['iam.user.read', 'audit.log.read']);
    expect(session.has('audit.log.read')).toBe(true);
    expect(session.has('iam.user.create')).toBe(false);
  });

  it('fetchMe marks loaded when not logged in', async () => {
    const { session } = setup(null);
    await expect(session.fetchMe()).resolves.toBeNull();
    expect(session.loaded).toBe(true);
    expect(session.isAuthenticated).toBe(false);
  });

  it('super admin has every permission', async () => {
    const { session } = setup(makeMe({ is_super_admin: true, permissions: [] }));
    await session.fetchMe();
    expect(session.isSuperAdmin).toBe(true);
    expect(session.has('anything.new')).toBe(true);
  });

  it('shares one request between concurrent fetchMe calls', async () => {
    const { api, session } = setup(makeMe());
    const [a, b] = await Promise.all([session.fetchMe(), session.fetchMe()]);
    expect(a).toBe(b);
    expect(api.me).toHaveBeenCalledTimes(1);

    await session.fetchMe();
    expect(api.me).toHaveBeenCalledTimes(2);
  });

  it('keeps the current state when fetchMe fails', async () => {
    const me = makeMe();
    const { api, session } = setup(me);
    await session.fetchMe();

    api.me.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    await expect(session.fetchMe()).rejects.toThrow('Failed to fetch');
    expect(session.me).toEqual(me);
    expect(session.isAuthenticated).toBe(true);
  });

  it('refresh is throttled and swallows errors', async () => {
    vi.useFakeTimers();
    const { api, session } = setup(makeMe());
    await session.fetchMe();

    await session.refresh();
    expect(api.me).toHaveBeenCalledTimes(1);

    vi.advanceTimersByTime(DEFAULT_REFRESH_INTERVAL_MS);
    api.me.mockRejectedValueOnce(new Error('boom'));
    await expect(session.refresh()).resolves.toBeUndefined();
    expect(api.me).toHaveBeenCalledTimes(2);
    expect(session.isAuthenticated).toBe(true);

    await session.refresh(0);
    expect(api.me).toHaveBeenCalledTimes(3);
  });

  it('refresh picks up permission changes', async () => {
    const { state, session } = setup(makeMe({ permissions: ['iam.user.read'] }));
    await session.fetchMe();

    state.current = makeMe({ permissions: ['audit.log.read'] });
    await session.refresh(0);
    expect(session.has('iam.user.read')).toBe(false);
    expect(session.has('audit.log.read')).toBe(true);
  });

  it('login stores the returned session', async () => {
    const me = makeMe({ must_change_password: true });
    const { api, session } = setup(null);
    api.login.mockResolvedValueOnce(me);

    await expect(session.login({ username: 'alice', password: 'secret' })).resolves.toEqual(me);
    expect(api.login).toHaveBeenCalledWith({ username: 'alice', password: 'secret' });
    expect(session.loaded).toBe(true);
    expect(session.mustChangePassword).toBe(true);
  });

  it('login failure leaves the store untouched', async () => {
    const { api, session } = setup(null);
    api.login.mockRejectedValueOnce(new Error('INVALID_CREDENTIALS'));

    await expect(session.login({ username: 'a', password: 'b' })).rejects.toThrow();
    expect(session.isAuthenticated).toBe(false);
  });

  it('logout clears the session even when the request fails', async () => {
    const { api, session } = setup(makeMe());
    await session.fetchMe();
    api.logout.mockRejectedValueOnce(new TypeError('Failed to fetch'));

    await expect(session.logout()).resolves.toBeUndefined();
    expect(session.me).toBeNull();
    expect(session.loaded).toBe(true);
  });

  it('changePassword clears must_change_password and refetches', async () => {
    const { api, session } = setup(makeMe({ must_change_password: true }));
    await session.fetchMe();

    await session.changePassword({ current_password: 'old', new_password: 'new-password-123' });
    expect(api.changePassword).toHaveBeenCalledWith({
      current_password: 'old',
      new_password: 'new-password-123',
    });
    expect(session.mustChangePassword).toBe(false);
    expect(api.me).toHaveBeenCalledTimes(2);
  });

  it('changePassword keeps the local result when the refetch fails', async () => {
    const { api, session } = setup(makeMe({ must_change_password: true }));
    await session.fetchMe();
    api.me.mockRejectedValueOnce(new TypeError('Failed to fetch'));

    await session.changePassword({ current_password: 'old', new_password: 'new' });
    expect(session.mustChangePassword).toBe(false);
  });

  it('ignores /me responses that arrive after logout', async () => {
    const { api, session } = setup(makeMe());
    await session.fetchMe();

    const late = deferred<SessionMe | null>();
    api.me.mockReturnValueOnce(late.promise);
    const inflight = session.fetchMe();
    session.reset();
    late.resolve(makeMe());
    await inflight;

    expect(session.me).toBeNull();
    expect(session.isAuthenticated).toBe(false);
  });

  it('reset marks the session as known logged out', async () => {
    const { session } = setup(makeMe());
    await session.fetchMe();
    session.reset();
    expect(session.me).toBeNull();
    expect(session.loaded).toBe(true);
    expect(session.permissions.size).toBe(0);
  });

  it('does not persist anything to web storage', async () => {
    const setItem = vi.spyOn(Storage.prototype, 'setItem');
    const { session } = setup(makeMe());
    await session.fetchMe();
    await session.login({ username: 'alice', password: 'x' });
    expect(setItem).not.toHaveBeenCalled();
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
    setItem.mockRestore();
  });

  it('supports a custom store id', () => {
    const { api } = fakeApi();
    const usePortalSession = defineSessionStore(api, { id: 'portal-session' });
    expect(usePortalSession.$id).toBe('portal-session');
  });
});
