import type { ProblemDetail } from '@agent-platform/api-client';
import { createPinia, setActivePinia } from 'pinia';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter } from 'vue-router';
import { defineSessionStore } from './session';
import {
  createAuthStatusRelay,
  createSessionStatusHandlers,
  PASSWORD_CHANGE_REQUIRED,
} from './status';
import { fakeApi, makeMe } from './test-utils';

const Page = { render: () => null };

function problem(code: string, status = 403): ProblemDetail {
  return { type: 'about:blank', title: code, status, code };
}

async function setup(signedIn = true) {
  const { api } = fakeApi(signedIn ? makeMe() : null);
  const session = defineSessionStore(api)();
  await session.fetchMe();
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/login', name: 'login', component: Page, meta: { public: true } },
      { path: '/403', name: 'forbidden', component: Page, meta: { public: true } },
      { path: '/users', name: 'users', component: Page },
    ],
  });
  const handlers = createSessionStatusHandlers({
    router,
    session: () => session,
    loginRoute: 'login',
  });
  return { api, session, router, handlers };
}

describe('createSessionStatusHandlers', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
  });

  it('on 401 clears the session and goes to login with the current page', async () => {
    const { session, router, handlers } = await setup();
    await router.push('/users?q=a');

    handlers.onUnauthorized(problem('UNAUTHENTICATED', 401));
    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe('login'));
    expect(router.currentRoute.value.query.redirect).toBe('/users?q=a');
    expect(session.isAuthenticated).toBe(false);
  });

  it('on 401 clears the session but stays put on public pages', async () => {
    const { session, router, handlers } = await setup();
    await router.push('/403');
    handlers.onUnauthorized(problem('UNAUTHENTICATED', 401));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(router.currentRoute.value.name).toBe('forbidden');
    expect(session.isAuthenticated).toBe(false);
  });

  it('ignores 401 while signed out (wrong password, first visit)', async () => {
    const { router, handlers } = await setup(false);
    await router.push('/users');
    handlers.onUnauthorized(problem('INVALID_CREDENTIALS', 401));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(router.currentRoute.value.name).toBe('users');
  });

  it('on 403 refreshes /me: throttled, but immediately for PASSWORD_CHANGE_REQUIRED', async () => {
    const { api, handlers } = await setup();
    expect(api.me).toHaveBeenCalledTimes(1);

    handlers.onForbidden(problem('PERMISSION_DENIED'));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(api.me).toHaveBeenCalledTimes(1);

    handlers.onForbidden(problem(PASSWORD_CHANGE_REQUIRED));
    await vi.waitFor(() => expect(api.me).toHaveBeenCalledTimes(2));
  });

  it('on 403 does nothing when signed out', async () => {
    const { api, handlers } = await setup(false);
    handlers.onForbidden(problem(PASSWORD_CHANGE_REQUIRED));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(api.me).toHaveBeenCalledTimes(1);
  });
});

describe('createAuthStatusRelay', () => {
  it('forwards to the bound handlers and can be unbound', () => {
    const relay = createAuthStatusRelay();
    const onUnauthorized = vi.fn();
    const onForbidden = vi.fn();

    relay.onUnauthorized(problem('A', 401));
    relay.bind({ onUnauthorized, onForbidden });
    relay.onUnauthorized(problem('B', 401));
    relay.onForbidden(problem('C'));
    relay.bind(undefined);
    relay.onForbidden(problem('D'));

    expect(onUnauthorized).toHaveBeenCalledTimes(1);
    expect(onUnauthorized).toHaveBeenCalledWith(expect.objectContaining({ code: 'B' }));
    expect(onForbidden).toHaveBeenCalledTimes(1);
    expect(onForbidden).toHaveBeenCalledWith(expect.objectContaining({ code: 'C' }));
  });

  it('works when the methods are passed around unbound', () => {
    const { bind, onForbidden } = createAuthStatusRelay();
    const handler = vi.fn();
    bind({ onUnauthorized: vi.fn(), onForbidden: handler });
    onForbidden(problem('X'));
    expect(handler).toHaveBeenCalledTimes(1);
  });
});
