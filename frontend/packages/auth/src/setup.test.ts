import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createApp, h, type App } from 'vue';
import { createMemoryHistory, createRouter } from 'vue-router';
import { Can } from './can';
import { defineSessionStore } from './session';
import { installAuth } from './setup';
import type { AuthStatusHandlers } from './status';
import { fakeApi, makeMe } from './test-utils';

const Page = { render: () => null };

let app: App | undefined;
let uninstall: (() => void) | undefined;

function setup() {
  const { api, state } = fakeApi(makeMe({ permissions: ['iam.user.read'] }));
  const session = defineSessionStore(api)();
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/login', name: 'login', component: Page, meta: { public: true } },
      { path: '/password', name: 'password', component: Page },
      { path: '/403', name: 'forbidden', component: Page, meta: { public: true } },
      { path: '/', name: 'home', component: Page },
      { path: '/audit', name: 'audit', component: Page, meta: { perm: 'audit.log.read' } },
    ],
  });
  let bound: AuthStatusHandlers | undefined;
  const bindStatusHandlers = vi.fn((next: AuthStatusHandlers | undefined) => {
    bound = next;
  });
  app = createApp(() => h(Can, { perm: 'iam.user.read' }, () => 'users'));
  uninstall = installAuth(app, router, {
    session: () => session,
    loginRoute: 'login',
    passwordRoute: 'password',
    forbiddenRoute: 'forbidden',
    bindStatusHandlers,
  });
  app.use(router);
  return { api, state, session, router, bindStatusHandlers, handlers: () => bound };
}

describe('installAuth', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
  });

  afterEach(() => {
    uninstall?.();
    app?.unmount();
    app = undefined;
    uninstall = undefined;
  });

  it('installs the guard, <Can> and the status handlers', async () => {
    const { session, router, handlers } = setup();
    await router.push('/audit');
    expect(router.currentRoute.value.name).toBe('forbidden');

    const el = document.createElement('div');
    app?.mount(el);
    expect(el.textContent).toBe('users');

    await router.push('/');
    handlers()?.onUnauthorized({ type: 'about:blank', title: '', status: 401 });
    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe('login'));
    expect(session.isAuthenticated).toBe(false);
  });

  it('refreshes /me when the window regains focus', async () => {
    const { api, router } = setup();
    await router.push('/');
    expect(api.me).toHaveBeenCalledTimes(1);

    vi.useFakeTimers({ now: Date.now() + 60_000 });
    window.dispatchEvent(new Event('focus'));
    await vi.runAllTimersAsync();
    vi.useRealTimers();
    expect(api.me).toHaveBeenCalledTimes(2);
  });

  it('unbinds the handlers and removes the guard on uninstall', async () => {
    const { api, router, bindStatusHandlers } = setup();
    uninstall?.();
    uninstall = undefined;

    expect(bindStatusHandlers).toHaveBeenLastCalledWith(undefined);
    await router.push('/audit');
    expect(router.currentRoute.value.name).toBe('audit');
    expect(api.me).not.toHaveBeenCalled();
  });
});
