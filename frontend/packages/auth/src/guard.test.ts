import { createPinia, setActivePinia } from 'pinia';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter, type RouteRecordRaw } from 'vue-router';
import { installAuthGuard, isRouteAllowed } from './guard';
import { defineSessionStore } from './session';
import { fakeApi, makeMe } from './test-utils';
import type { SessionMe } from './types';

const Page = { render: () => null };

const routes: RouteRecordRaw[] = [
  { path: '/login', name: 'login', component: Page, meta: { public: true } },
  { path: '/password', name: 'password', component: Page },
  { path: '/403', name: 'forbidden', component: Page, meta: { public: true } },
  { path: '/', name: 'home', component: Page },
  { path: '/users', name: 'users', component: Page, meta: { perm: 'iam.user.read' } },
  { path: '/audit', name: 'audit', component: Page, meta: { perm: 'audit.log.read' } },
  {
    path: '/admin',
    meta: { perm: 'iam.admin' },
    children: [{ path: 'tools', name: 'admin-tools', component: Page }],
  },
  { path: '/:pathMatch(.*)*', name: 'not-found', component: Page, meta: { public: true } },
];

function setup(initial: SessionMe | null) {
  const { api, state } = fakeApi(initial);
  const session = defineSessionStore(api)();
  const router = createRouter({ history: createMemoryHistory(), routes });
  const uninstall = installAuthGuard(router, {
    session: () => session,
    loginRoute: 'login',
    passwordRoute: 'password',
    forbiddenRoute: 'forbidden',
  });
  const current = () => router.currentRoute.value;
  return { api, state, session, router, uninstall, current };
}

describe('installAuthGuard', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
  });

  it('sends anonymous users to the login page with redirect', async () => {
    const { api, router, current } = setup(null);
    await router.push('/users?q=alice');

    expect(current().name).toBe('login');
    expect(current().query.redirect).toBe('/users?q=alice');
    expect(api.me).toHaveBeenCalledTimes(1);
  });

  it('omits redirect when the target is the home page', async () => {
    const { router, current } = setup(null);
    await router.push('/');
    expect(current().fullPath).toBe('/login');
  });

  it('lets permitted users through and loads the session only once', async () => {
    const { api, router, current } = setup(makeMe({ permissions: ['iam.user.read'] }));
    await router.push('/users');
    expect(current().name).toBe('users');

    await router.push('/');
    expect(current().name).toBe('home');
    expect(api.me).toHaveBeenCalledTimes(1);
  });

  it('sends users without the permission to the 403 page', async () => {
    const { router, current } = setup(makeMe({ permissions: ['iam.user.read'] }));
    await router.push('/audit');
    expect(current().name).toBe('forbidden');
  });

  it('checks permissions declared on parent routes', async () => {
    const { router, current } = setup(makeMe({ permissions: [] }));
    await router.push('/admin/tools');
    expect(current().name).toBe('forbidden');
  });

  it('lets super admins in everywhere', async () => {
    const { router, current } = setup(makeMe({ is_super_admin: true, permissions: [] }));
    await router.push('/admin/tools');
    expect(current().name).toBe('admin-tools');
  });

  it('forces the password page while a change is required', async () => {
    const { router, current } = setup(makeMe({ must_change_password: true }));
    await router.push('/users');
    expect(current().name).toBe('password');

    await router.push('/');
    expect(current().name).toBe('password');
  });

  it('allows the password page for normal users too', async () => {
    const { router, current } = setup(makeMe());
    await router.push('/password');
    expect(current().name).toBe('password');
  });

  it('does not load the session for public routes', async () => {
    const { api, router, current } = setup(makeMe());
    await router.push('/403');
    expect(current().name).toBe('forbidden');

    await router.push('/no/such/page');
    expect(current().name).toBe('not-found');
    expect(api.me).not.toHaveBeenCalled();
  });

  it('keeps anonymous users on the login page', async () => {
    const { api, router, current } = setup(null);
    await router.push('/login?redirect=/users');
    expect(current().name).toBe('login');
    expect(api.me).toHaveBeenCalledTimes(1);
  });

  it('redirects signed-in users away from the login page', async () => {
    const { router, current } = setup(makeMe({ permissions: ['audit.log.read'] }));
    await router.push('/login');
    expect(current().fullPath).toBe('/');

    await router.push('/login?redirect=/audit');
    expect(current().fullPath).toBe('/audit');
  });

  it('ignores unsafe or looping redirect targets', async () => {
    const { router, current } = setup(makeMe());
    await router.push('/users');

    await router.push({ path: '/login', query: { redirect: '//evil.com' } });
    expect(current().fullPath).toBe('/');

    await router.push('/users');
    await router.push({ path: '/login', query: { redirect: '/login?redirect=/x' } });
    expect(current().fullPath).toBe('/');
  });

  it('treats network errors as signed out and retries on the next navigation', async () => {
    const { api, session, router, current } = setup(makeMe());
    // 第一次是目标页，第二次是被带去的登录页，都失败
    api.me
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockRejectedValueOnce(new TypeError('Failed to fetch'));

    await router.push('/users');
    expect(current().name).toBe('login');
    expect(current().query.redirect).toBe('/users');
    expect(session.loaded).toBe(false);

    await router.push('/users');
    expect(current().name).toBe('users');
    expect(api.me).toHaveBeenCalledTimes(3);
  });

  it('moves to the 403 page when a refresh removes the permission', async () => {
    const { state, session, router, current } = setup(makeMe({ permissions: ['iam.user.read'] }));
    await router.push('/users');

    state.current = makeMe({ permissions: [] });
    await session.refresh(0);
    await vi.waitFor(() => expect(current().name).toBe('forbidden'));
  });

  it('moves to the password page when a refresh requires a change', async () => {
    const { state, session, router, current } = setup(makeMe());
    await router.push('/users');

    state.current = makeMe({ must_change_password: true });
    await session.refresh(0);
    await vi.waitFor(() => expect(current().name).toBe('password'));
  });

  it('leaves sign-out navigation to the caller', async () => {
    const { session, router, current } = setup(makeMe());
    await router.push('/users');

    session.reset();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(current().name).toBe('users');
  });

  it('can be uninstalled', async () => {
    const { api, router, uninstall, current } = setup(null);
    uninstall();
    await router.push('/users');
    expect(current().name).toBe('users');
    expect(api.me).not.toHaveBeenCalled();
  });
});

describe('isRouteAllowed', () => {
  it('requires every matched perm', () => {
    const route = {
      matched: [{ meta: { perm: 'a' } }, { meta: {} }, { meta: { perm: 'b' } }],
    } as unknown as Parameters<typeof isRouteAllowed>[0];

    expect(isRouteAllowed(route, (code) => code === 'a' || code === 'b')).toBe(true);
    expect(isRouteAllowed(route, (code) => code === 'a')).toBe(false);
  });
});
