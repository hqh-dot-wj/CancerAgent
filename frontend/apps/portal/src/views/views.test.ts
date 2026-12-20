import type { components } from '@agent-platform/api-client';
import { createPinia } from 'pinia';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { type App as VueApp, createApp, nextTick } from 'vue';
import { createMemoryHistory, createRouter, type Router } from 'vue-router';
import App from '@/App.vue';
import { setupAuth } from '@/plugins/auth';
import { i18n } from '@/plugins/i18n';
import { ROUTE_NAMES, routes } from '@/router/routes';

type MeOut = components['schemas']['MeOut'];
type Handler = (path: string, init: RequestInit | undefined) => Response | undefined;

function me(overrides: Partial<MeOut> = {}): MeOut {
  return {
    user: { id: 'u1', username: 'alice', display_name: '爱丽丝', email: null },
    permissions: [],
    is_super_admin: false,
    must_change_password: false,
    password_policy: { min_length: 20, max_length: 64 },
    ...overrides,
  };
}

function json(body: unknown, status = 200): Response {
  const type = status < 400 ? 'application/json' : 'application/problem+json';
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': type } });
}

function problem(status: number, code: string, detail?: string): Response {
  return json({ type: 'about:blank', title: code, status, code, detail }, status);
}

let app: VueApp | undefined;
let uninstall: (() => void) | undefined;
let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>;
let root: HTMLElement;

/** current 是 /me 的结果；handler 处理其余请求（返回 undefined 时按 204） */
async function start(
  path: string,
  current: () => MeOut | null,
  handler?: Handler,
): Promise<Router> {
  fetchMock = vi.fn<typeof fetch>(async (input, init) => {
    const url = String(input);
    if (url === '/api/auth/v1/me') {
      const value = current();
      return value ? json(value) : problem(401, 'UNAUTHENTICATED');
    }
    return handler?.(url, init) ?? new Response(null, { status: 204 });
  });
  vi.stubGlobal('fetch', fetchMock);
  const pinia = createPinia();
  const router = createRouter({ history: createMemoryHistory(), routes });
  app = createApp(App);
  app.use(pinia).use(i18n);
  uninstall = setupAuth(app, pinia, router);
  await router.push(path);
  app.use(router);
  root = document.createElement('div');
  document.body.append(root);
  app.mount(root);
  await vi.waitFor(() => expect(root.querySelector('form, h1')).not.toBeNull());
  return router;
}

function type(selector: string, value: string): HTMLInputElement {
  const input = root.querySelector<HTMLInputElement>(selector);
  if (!input) {
    throw new Error(`missing ${selector}`);
  }
  input.value = value;
  input.dispatchEvent(new Event('input'));
  return input;
}

function submitButton(): HTMLButtonElement | null {
  return root.querySelector<HTMLButtonElement>('button[type="submit"]');
}

function bodyOf(path: string): unknown {
  const call = fetchMock.mock.calls.find(([input]) => String(input) === path);
  return call ? JSON.parse(String(call[1]?.body)) : undefined;
}

afterEach(() => {
  uninstall?.();
  app?.unmount();
  app = undefined;
  document.body.innerHTML = '';
  vi.unstubAllGlobals();
});

describe('LoginView', () => {
  it('signs in and goes back to the page that asked for it', async () => {
    let signedIn: MeOut | null = null;
    const router = await start(
      '/password',
      () => signedIn,
      (path) => {
        if (path === '/api/auth/v1/login') {
          signedIn = me();
          return json(signedIn);
        }
        return undefined;
      },
    );
    expect(router.currentRoute.value.query).toEqual({ redirect: '/password' });
    expect(root.querySelector('h1')?.textContent).toBe('企业智能体平台 · 前台门户');
    expect(submitButton()?.disabled).toBe(true);

    type('input[name="username"]', ' alice ');
    type('input[name="password"]', 'correct horse battery');
    await nextTick();
    submitButton()?.click();

    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe(ROUTE_NAMES.password));
    expect(bodyOf('/api/auth/v1/login')).toEqual({
      username: 'alice',
      password: 'correct horse battery',
    });
  });

  it('announces a failed sign-in next to the fields', async () => {
    await start(
      '/login',
      () => null,
      () => problem(401, 'INVALID_CREDENTIALS'),
    );
    const username = type('input[name="username"]', 'alice');
    type('input[name="password"]', 'wrong');
    await nextTick();
    submitButton()?.click();

    const live = root.querySelector('[aria-live="assertive"]');
    await vi.waitFor(() => expect(live?.textContent?.trim()).toBe('账号或密码错误'));
    expect(username.getAttribute('aria-invalid')).toBe('true');
    expect(username.getAttribute('aria-describedby')).toBe('login-error');
    expect(username.getAttribute('aria-label')).toBe('用户名');
  });
});

describe('PasswordView', () => {
  it('has no way out while the change is required, and checks the new password', async () => {
    await start('/', () => me({ must_change_password: true }));
    await vi.waitFor(() => expect(root.textContent).toContain('确认新密码'));

    expect([...root.querySelectorAll('button')].map((b) => b.textContent?.trim())).not.toContain(
      '取消',
    );
    const next = type('#password-next', 'short');
    expect(next.minLength).toBe(20);
    expect(next.maxLength).toBe(64);
    next.dispatchEvent(new Event('blur'));
    await nextTick();
    expect(root.querySelector('#password-next-error')?.textContent?.trim()).toBe('至少 20 个字符');
    expect(next.getAttribute('aria-describedby')).toBe('password-next-error');

    type('#password-next', 'a much longer new password');
    const confirm = type('#password-confirm', 'something else entirely');
    confirm.dispatchEvent(new Event('blur'));
    await nextTick();
    expect(root.querySelector('#password-confirm-error')?.textContent?.trim()).toBe(
      '两次输入的密码不一致',
    );
    expect(root.querySelector('#password-next-error')).toBeNull();
  });

  it('puts a wrong current password under that field', async () => {
    await start(
      '/password',
      () => me(),
      () => problem(400, 'INVALID_CURRENT_PASSWORD'),
    );
    await vi.waitFor(() => expect(root.textContent).toContain('取消'));
    type('#password-current', 'not my password');
    type('#password-next', 'a much longer new password');
    type('#password-confirm', 'a much longer new password');
    await nextTick();
    submitButton()?.click();

    await vi.waitFor(() =>
      expect(root.querySelector('#password-current-error')?.textContent?.trim()).toBe(
        '当前密码错误',
      ),
    );
  });

  it('changes the password, says so and goes home', async () => {
    let current = me({ must_change_password: true });
    const router = await start(
      '/password',
      () => current,
      (path) => {
        if (path === '/api/auth/v1/password') {
          current = me();
        }
        return undefined;
      },
    );
    type('#password-current', 'initial password 123');
    type('#password-next', 'a much longer new password');
    type('#password-confirm', 'a much longer new password');
    await nextTick();
    submitButton()?.click();

    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe(ROUTE_NAMES.home));
    expect(bodyOf('/api/auth/v1/password')).toEqual({
      current_password: 'initial password 123',
      new_password: 'a much longer new password',
    });
    expect(root.querySelector('[aria-live="polite"]')?.textContent).toContain('密码已修改');
  });
});

describe('PortalLayout', () => {
  it('shows who is signed in and signs out', async () => {
    let current: MeOut | null = me();
    const router = await start(
      '/',
      () => current,
      (path) => {
        if (path === '/api/auth/v1/logout') {
          current = null;
        }
        return undefined;
      },
    );
    expect(root.querySelector('header')?.textContent).toContain('爱丽丝');
    const link = [...root.querySelectorAll('a')].find((a) => a.textContent?.trim() === '修改密码');
    expect(link?.getAttribute('href')).toBe('/password');

    const logout = [...root.querySelectorAll('button')].find(
      (b) => b.textContent?.trim() === '退出登录',
    );
    logout?.click();
    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe(ROUTE_NAMES.login));
    expect(router.currentRoute.value.query).toEqual({});
    expect(fetchMock.mock.calls.some(([input]) => String(input) === '/api/auth/v1/logout')).toBe(
      true,
    );
  });
});
