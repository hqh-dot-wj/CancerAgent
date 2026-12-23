import { describe, expect, it, vi } from 'vitest';
import type { Me, PackageListItem } from '@/api/types';
import { POLL_INTERVAL_MS } from '@/composables/usePolling';
import {
  type ApiStub,
  findButton,
  makeBrief,
  makeListItem,
  openPage,
  OWNER,
  type Page,
  pageOf,
  pageText,
  REVIEWER,
  stubApi,
  waitFor,
} from '@/testing';

const LIST = 'GET /packages';

async function openList(
  items: PackageListItem[],
  me: Me = OWNER,
  query = '',
): Promise<Page & { api: ApiStub }> {
  const api = stubApi({ [LIST]: pageOf(items) });
  const page = await openPage(`/packages${query}`, me);
  await waitFor(() => expect(document.querySelector('.el-table')).not.toBeNull());
  await waitFor(() => expect(api.sent(LIST).length).toBeGreaterThan(0));
  return { ...page, api };
}

const headers = () =>
  [...document.querySelectorAll('.el-table__header th')].map((cell) => cell.textContent?.trim());

/** 筛选框里填完按回车（失去焦点） */
function commitInput(name: string, value: string): void {
  const input = document.querySelector<HTMLInputElement>(`[name="${name}"]`);
  if (input) {
    input.value = value;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
  }
}

describe('PackageListView', () => {
  it('发布者只看自己的：没有发布者这一列和筛选，能上传', async () => {
    await openList([makeListItem()]);
    await waitFor(() => expect(pageText()).toContain('抖音作品发布'));
    expect(headers()).not.toContain('发布者');
    expect(document.querySelector('[name="publisher"]')).toBeNull();
    expect(findButton('上传')).toBeDefined();
    expect(pageText()).toContain('共 1 条');
  });

  it('仓库人员看全部发布者的，不能上传；按发布者筛选记在地址里', async () => {
    const { api, router } = await openList([makeListItem()], REVIEWER, '?publisher=example-team');
    expect(headers()).toContain('发布者');
    expect(findButton('上传')).toBeUndefined();
    expect(api.sent(LIST)[0]?.query.get('publisher')).toBe('example-team');
    commitInput('publisher', ' other-team ');
    await waitFor(() => expect(api.sent(LIST).at(-1)?.query.get('publisher')).toBe('other-team'));
    expect(router.currentRoute.value.query).toEqual({ publisher: 'other-team' });
    commitInput('publisher', '');
    await waitFor(() => expect(api.sent(LIST).at(-1)?.query.has('publisher')).toBe(false));
  });

  it('还没有包时引导去上传；筛选没有结果时只说没有', async () => {
    const { api } = await openList([]);
    await waitFor(() => expect(pageText()).toContain('暂无包'));
    const uploads = () => document.querySelectorAll('.el-table button').length;
    expect(uploads()).toBe(1);
    commitInput('q', '没有的包');
    await waitFor(() => expect(api.sent(LIST).at(-1)?.query.get('q')).toBe('没有的包'));
    await waitFor(() => expect(uploads()).toBe(0));
  });

  it('最新的版本还在检查时自动刷新，定下来就停', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const { api } = await openList([makeListItem({ latest: makeBrief({ status: 'checking' }) })]);
    await waitFor(() => expect(pageText()).toContain('检查中'));
    api.on(LIST, pageOf([makeListItem({ latest: makeBrief({ status: 'published' }) })]));
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS);
    await waitFor(() =>
      expect(document.querySelector('.el-table__row')?.textContent).toContain('已发布'),
    );
    const settled = api.sent(LIST).length;
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS * 5);
    expect(api.sent(LIST)).toHaveLength(settled);
  });
});
