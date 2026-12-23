import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter } from 'vue-router';
import { waitFor } from '@/testing';
import { installRecovery } from './recovery';

const PAGE = { render: () => null };
const GONE = 'Failed to fetch dynamically imported module: https://store.test/assets/a.js';
const reload = vi.fn();
const pushState = vi.spyOn(window.history, 'pushState');
const message = () => document.querySelector('.el-message--error')?.textContent;

/** 开着首页，/upload 那一页加载不出来 */
async function openPageWithout(reason: Error) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: PAGE },
      { path: '/members', component: PAGE },
      { path: '/upload', component: () => Promise.reject(reason) },
    ],
  });
  installRecovery(router);
  await router.push('/');
  return router;
}

beforeEach(() => {
  sessionStorage.clear();
  reload.mockClear();
  pushState.mockClear();
  // 出错的原因要留在控制台里，用例里不用打出来
  vi.spyOn(console, 'error').mockImplementation(() => undefined);
  vi.stubGlobal('location', { reload });
});

describe('用着的时候，要去的那一页加载不出来', () => {
  it.each([
    ['Chrome', GONE],
    ['Firefox', 'error loading dynamically imported module: https://store.test/assets/a.js'],
    ['Safari', 'Importing a module script failed.'],
    ['Vite 预加载样式', 'Unable to preload CSS for /assets/a.css'],
  ])('分块没了（%s 的说法）：整页刷新，打开要去的那一页', async (_, text) => {
    const router = await openPageWithout(new TypeError(text));
    await router.push('/upload?from=menu').catch(() => undefined);
    expect(reload).toHaveBeenCalledTimes(1);
    expect(pushState).toHaveBeenCalledWith(null, '', '/upload?from=menu');
    expect(message()).toBeUndefined();
  });

  it('刷过一次还不行的不再刷，提示一句；打开过别的页面以后又能刷', async () => {
    const router = await openPageWithout(new TypeError(GONE));
    await router.push('/upload').catch(() => undefined);
    await router.push('/upload').catch(() => undefined);
    expect(reload).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(message()).toContain('页面没有加载出来'));

    await router.push('/members');
    await router.push('/upload').catch(() => undefined);
    expect(reload).toHaveBeenCalledTimes(2);
  });

  it('浏览器不让存，记不下刷没刷过：不自动刷，提示一句', async () => {
    vi.stubGlobal('sessionStorage', undefined);
    const router = await openPageWithout(new TypeError(GONE));
    await router.push('/upload').catch(() => undefined);
    await waitFor(() => expect(message()).toContain('页面没有加载出来'));
    expect(reload).not.toHaveBeenCalled();
  });

  it('断网时也是这个说法：不刷新，留在原页提示一句；连上以后再点就行', async () => {
    const onLine = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
    const router = await openPageWithout(new TypeError(GONE));
    await router.push('/upload').catch(() => undefined);
    await waitFor(() => expect(message()).toContain('页面没有加载出来'));
    expect(reload).not.toHaveBeenCalled();
    expect(router.currentRoute.value.path).toBe('/');

    onLine.mockReturnValue(true);
    await router.push('/upload').catch(() => undefined);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('不是分块的问题：不刷新，提示一句，原因留在控制台', async () => {
    const reason = new Error('页面自己的错误');
    const router = await openPageWithout(reason);
    await router.push('/upload').catch(() => undefined);
    await waitFor(() => expect(message()).toContain('页面没有加载出来'));
    expect(reload).not.toHaveBeenCalled();
    expect(console.error).toHaveBeenCalledWith(reason);
    expect(router.currentRoute.value.path).toBe('/');
  });
});
