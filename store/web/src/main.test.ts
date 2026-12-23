import { flushPromises } from '@vue/test-utils';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Component } from 'vue';
import { clickButton, waitFor } from '@/testing';

const LOAD_FAILED = '页面没有加载出来';
const reload = vi.fn();
const screen = () => document.querySelector('#app')?.textContent ?? '';

/**
 * 照正式的入口启动一次，和刷新页面一样：代码重新来过，sessionStorage 还在。
 * loadPage 是首屏那一页的分块。
 */
async function boot(loadPage: () => Promise<Component>): Promise<void> {
  document.body.innerHTML = '<div id="app"></div>';
  vi.resetModules();
  // 每次都重新登记：工厂的结果会缓存，不然几次启动用的是同一个路由
  vi.doMock('@/router', async () => {
    const { createMemoryHistory, createRouter } = await import('vue-router');
    const page = { path: '/:rest(.*)*', component: loadPage, meta: { public: true } };
    return { router: createRouter({ history: createMemoryHistory(), routes: [page] }) };
  });
  await import('./main');
  await flushPromises();
}

beforeEach(() => {
  sessionStorage.clear();
  reload.mockClear();
  // 出错的原因要留在控制台里，用例里不用打出来
  vi.spyOn(console, 'error').mockImplementation(() => undefined);
  // jsdom 没有 matchMedia，也不会真的刷新
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: () => undefined }));
  vi.stubGlobal('location', { href: 'http://store.test/', reload });
  vi.stubGlobal('fetch', async () => Response.json({ locale: 'zh-CN', theme: 'light' }));
});

describe('启动', () => {
  it('分块都在：正常显示', async () => {
    await boot(() => Promise.resolve({ render: () => '首屏的内容' }));
    await waitFor(() => expect(screen()).toBe('首屏的内容'));
    expect(reload).not.toHaveBeenCalled();
  });

  it('首屏的分块没了（缓存着旧页面）：自动刷新一次；还不行就停下来说明，不留白屏', async () => {
    const gone = () =>
      Promise.reject(
        new TypeError('Failed to fetch dynamically imported module: /assets/LoginView-old.js'),
      );
    await boot(gone);
    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1));
    expect(screen()).toBe('');

    await boot(gone);
    await waitFor(() => expect(screen()).toContain(LOAD_FAILED));
    expect(reload).toHaveBeenCalledTimes(1);
    clickButton('重试');
    expect(reload).toHaveBeenCalledTimes(2);
  });

  it('别的原因启动不了：不自动刷新，直接说明，留下「重试」', async () => {
    const reason = new Error('启动时的别的错误');
    await boot(() => Promise.reject(reason));
    await waitFor(() => expect(screen()).toContain(LOAD_FAILED));
    expect(reload).not.toHaveBeenCalled();
    expect(console.error).toHaveBeenCalledWith(reason);
    clickButton('重试');
    expect(reload).toHaveBeenCalledTimes(1);
  });
});
