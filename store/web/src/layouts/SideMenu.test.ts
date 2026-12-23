import { flushPromises } from '@vue/test-utils';
import { describe, expect, it } from 'vitest';
import { makePackage, openPage, OWNER, type Page, pageOf, stubApi, waitFor } from '@/testing';

const PACKAGE = '/packages/com.example/douyin-publisher';

const links = () => [...document.querySelectorAll<HTMLAnchorElement>('.side-menu a[href]')];
const textOf = (element: Element | null | undefined) => element?.textContent?.trim();

function link(text: string): HTMLAnchorElement {
  const found = links().find((item) => textOf(item) === text);
  if (!found) {
    throw new Error(`菜单里没有这个链接：${text}`);
  }
  return found;
}

/** 标了 aria-current 的菜单项，高亮的样式也认它 */
const current = () =>
  links()
    .filter((item) => item.hasAttribute('aria-current'))
    .map((item) => [textOf(item), item.getAttribute('aria-current')]);

async function openAt(path: string): Promise<Page> {
  stubApi({ 'GET /packages': pageOf([]), [`GET ${PACKAGE}`]: makePackage() });
  const page = await openPage(path, OWNER);
  await flushPromises();
  return page;
}

describe('SideMenu', () => {
  it('每一项都是能聚焦的链接，按回车（浏览器会当成点击）就进那一页', async () => {
    const { router } = await openAt('/packages');
    expect(links().map((item) => item.getAttribute('href'))).toEqual([
      '/packages',
      '/upload',
      '/namespaces',
      '/members',
    ]);
    const upload = link('上传');
    upload.focus();
    expect(document.activeElement).toBe(upload);
    expect(upload.tabIndex).toBe(0);
    upload.click();
    await waitFor(() => expect(router.currentRoute.value.path).toBe('/upload'));
  });

  it('当前页标上 aria-current，换了页面跟着变', async () => {
    const { router } = await openAt('/packages');
    expect(current()).toEqual([['包', 'page']]);
    await router.push('/upload');
    await flushPromises();
    expect(current()).toEqual([['上传', 'page']]);
  });

  it('详情页标的是它所属的列表，不说成当前页；不在菜单里的页面一项都不标', async () => {
    const { router } = await openAt(PACKAGE);
    expect(current()).toEqual([['包', 'true']]);
    await router.push('/account');
    await flushPromises();
    expect(current()).toEqual([]);
  });

  it('按住 Ctrl 点是在新标签页打开：这一页不动，高亮也不动', async () => {
    const { router } = await openAt('/packages');
    // jsdom 不会真的打开新标签页，拦下默认动作免得它报错
    const stop = (event: Event): void => event.preventDefault();
    window.addEventListener('click', stop, { once: true });
    link('上传').dispatchEvent(
      new MouseEvent('click', { bubbles: true, cancelable: true, ctrlKey: true }),
    );
    await flushPromises();
    window.removeEventListener('click', stop);
    expect(router.currentRoute.value.path).toBe('/packages');
    expect(current()).toEqual([['包', 'page']]);
  });
});
