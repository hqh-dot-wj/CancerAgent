import type { components } from '@agent-platform/api-client';
import { createPinia } from 'pinia';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { type App as VueApp, createApp } from 'vue';
import { createMemoryHistory, createRouter, type Router } from 'vue-router';
import App from '@/App.vue';
import { setupAuth } from '@/plugins/auth';
import { i18n } from '@/plugins/i18n';
import { pageTitle } from './index';
import { ROUTE_NAMES, routes } from './routes';

type MeOut = components['schemas']['MeOut'];

function me(overrides: Partial<MeOut> = {}): MeOut {
  return {
    user: { id: 'u1', username: 'alice', display_name: '爱丽丝', email: null },
    permissions: [],
    is_super_admin: false,
    must_change_password: false,
    password_policy: { min_length: 15, max_length: 128 },
    ...overrides,
  };
}

function json(body: unknown, status = 200): Response {
  const type = status < 400 ? 'application/json' : 'application/problem+json';
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': type } });
}

const unauthenticated = () =>
  json({ type: 'about:blank', title: 'x', status: 401, code: 'UNAUTHENTICATED' }, 401);

let app: VueApp | undefined;
let uninstall: (() => void) | undefined;

async function start(path: string, current: MeOut | null): Promise<Router> {
  vi.stubGlobal(
    'fetch',
    vi.fn<typeof fetch>(async () => (current ? json(current) : unauthenticated())),
  );
  const pinia = createPinia();
  const router = createRouter({ history: createMemoryHistory(), routes });
  app = createApp(App);
  app.use(pinia).use(i18n);
  uninstall = setupAuth(app, pinia, router);
  await router.push(path);
  app.use(router);
  app.mount(document.createElement('div'));
  return router;
}

describe('portal routes', () => {
  afterEach(() => {
    uninstall?.();
    app?.unmount();
    app = undefined;
    vi.unstubAllGlobals();
  });

  it('sends visitors to the login page, remembering where they were going', async () => {
    const home = await start('/', null);
    expect(home.currentRoute.value.name).toBe(ROUTE_NAMES.login);
    expect(home.currentRoute.value.query).toEqual({});
    app?.unmount();
    uninstall?.();

    const password = await start('/password', null);
    expect(password.currentRoute.value.name).toBe(ROUTE_NAMES.login);
    expect(password.currentRoute.value.query).toEqual({ redirect: '/password' });
  });

  it('keeps a pending password change on the password page', async () => {
    const router = await start('/', me({ must_change_password: true }));
    expect(router.currentRoute.value.name).toBe(ROUTE_NAMES.password);
  });

  it('lets signed-in users in and sends unknown paths home', async () => {
    const router = await start('/nowhere', me());
    expect(router.currentRoute.value.name).toBe(ROUTE_NAMES.home);
    await router.push('/password');
    expect(router.currentRoute.value.name).toBe(ROUTE_NAMES.password);
  });

  it('skips the login page once signed in', async () => {
    const router = await start('/login?redirect=/password', me());
    expect(router.currentRoute.value.fullPath).toBe('/password');
  });

  it('titles the tab with the page name', () => {
    expect(pageTitle({ i18nKey: 'auth.login' })).toBe('登录 - 企业智能体平台 · 前台门户');
    expect(pageTitle({})).toBe('企业智能体平台 · 前台门户');
  });
});
