/**
 * 组件测试共用的工具，只给 *.test.ts 用：接口在 fetch 一层换成替身，路由、守卫、会话都是真的。
 */
import { enableAutoUnmount, mount, type VueWrapper } from '@vue/test-utils';
import { ElMessage, ElMessageBox } from 'element-plus';
import { createPinia, type Pinia, setActivePinia } from 'pinia';
import { afterEach, vi } from 'vitest';
import { createMemoryHistory, createRouter, type Router } from 'vue-router';
import type { PackageIssue } from '@/api/http';
import type { Me } from '@/api/types';
import App from '@/App.vue';
import { i18n } from '@/plugins/i18n';
import { installGuard, watchAccess } from '@/router/guard';
import { routes } from '@/router/routes';
import { useSessionStore } from '@/stores/session';

export * from './fixtures';

const API_PREFIX = '/store/api/v1';
const HTTP_OK = 200;
const HTTP_NO_CONTENT = 204;
const HTTP_NOT_FOUND = 404;
/** 页面都是用到才加载的，第一次打开要现编译，机器忙的时候不止一秒 */
const WAIT_TIMEOUT_MS = 10_000;

export interface ApiCall {
  method: string;
  /** 不带 /store/api/v1 和查询参数 */
  path: string;
  query: URLSearchParams;
  headers: Headers;
  /** JSON 解析好了；上传的是 FormData */
  body: unknown;
}

/** 后端返回的错误 */
export class Problem {
  readonly status: number;
  readonly code: string;
  readonly extra: { detail?: string; issues?: PackageIssue[] };

  constructor(status: number, code: string, extra: Problem['extra'] = {}) {
    this.status = status;
    this.code = code;
    this.extra = extra;
  }
}

/** 直接给响应体，或者按请求算出来；返回 Problem 就是报错，undefined 是 204 */
export type Reply = object | null | ((call: ApiCall) => unknown);

export interface ApiStub {
  /** 收到的全部请求，按先后 */
  readonly calls: ApiCall[];
  /** 键是「方法 路径」，如 'GET /me'；后设的盖掉先设的 */
  on(route: string, reply: Reply): void;
  /** 发到某个接口的请求 */
  sent(route: string): ApiCall[];
}

function parseBody(body: BodyInit | null | undefined): unknown {
  return typeof body === 'string' ? JSON.parse(body) : body;
}

function toResponse(result: unknown): Response {
  if (result === undefined) {
    return new Response(null, { status: HTTP_NO_CONTENT });
  }
  if (!(result instanceof Problem)) {
    return Response.json(result, { status: HTTP_OK });
  }
  const { status, code, extra } = result;
  return Response.json(
    { title: code, status, code, ...extra },
    { status, headers: { 'Content-Type': 'application/problem+json' } },
  );
}

/** 把 fetch 换成替身。没设的接口返回 404，测试里漏设时看得出来 */
export function stubApi(replies: Record<string, Reply> = {}): ApiStub {
  const handlers = new Map(Object.entries(replies));
  const calls: ApiCall[] = [];
  vi.stubGlobal('fetch', async (input: string, init: RequestInit = {}) => {
    const url = new URL(input, 'http://store.test');
    const call: ApiCall = {
      method: init.method ?? 'GET',
      path: decodeURIComponent(url.pathname.replace(API_PREFIX, '')),
      query: url.searchParams,
      headers: new Headers(init.headers),
      body: parseBody(init.body),
    };
    calls.push(call);
    const reply = handlers.get(`${call.method} ${call.path}`);
    if (reply === undefined) {
      return toResponse(new Problem(HTTP_NOT_FOUND, 'NOT_STUBBED', { detail: call.path }));
    }
    return toResponse(typeof reply === 'function' ? await reply(call) : reply);
  });
  return {
    calls,
    on: (route, reply) => void handlers.set(route, reply),
    sent: (route) => calls.filter((call) => `${call.method} ${call.path}` === route),
  };
}

export interface Page {
  wrapper: VueWrapper;
  router: Router;
}

/**
 * 以 me 的身份打开一个地址：整个应用照正式的样子跑，只有接口是替身。me 为空是没登录，
 * 'unknown' 是刚打开页面、还没问过 /me。
 */
export async function openPage(path: string, me: Me | 'unknown' | null = null): Promise<Page> {
  const pinia: Pinia = createPinia();
  setActivePinia(pinia);
  const session = useSessionStore(pinia);
  if (me !== 'unknown') {
    session.me = me;
    session.loaded = true;
  }
  const router = createRouter({ history: createMemoryHistory(), routes });
  installGuard(router, () => session);
  watchAccess(router, session);
  await router.push(path);
  const wrapper = mount(App, {
    attachTo: document.body,
    global: { plugins: [pinia, i18n, router] },
  });
  return { wrapper, router };
}

/** 反复检查，直到不再报错 */
export function waitFor<T>(check: () => T | Promise<T>): Promise<T> {
  return vi.waitFor(check, { timeout: WAIT_TIMEOUT_MS });
}

/** 页面上（含挂到 body 上的弹窗）能看到的文字 */
export function pageText(): string {
  return document.body.textContent ?? '';
}

/** 按文字找按钮，含弹窗里的 */
export function findButton(text: string): HTMLButtonElement | undefined {
  return [...document.querySelectorAll('button')].find(
    (button) => button.textContent?.trim() === text,
  );
}

/** 点一个按钮；没有它，或者它不可用时报错 */
export function clickButton(text: string): void {
  const button = findButton(text);
  if (!button || button.disabled) {
    throw new Error(`按钮不存在或者不可用：${text}`);
  }
  button.click();
}

/** 往输入框里填值，按 name 找，含弹窗里的 */
export function fillInput(name: string, value: string): void {
  const input = document.querySelector<HTMLInputElement>(`[name="${name}"]`);
  if (!input) {
    throw new Error(`没有这个输入框：${name}`);
  }
  input.value = value;
  input.dispatchEvent(new Event('input', { bubbles: true }));
}

enableAutoUnmount(afterEach);
afterEach(() => {
  ElMessage.closeAll();
  ElMessageBox.close();
  document.body.innerHTML = '';
  vi.unstubAllGlobals();
  vi.useRealTimers();
});
