import { flushPromises } from '@vue/test-utils';
import { describe, expect, it, vi } from 'vitest';
import type { ReviewQueueItem } from '@/api/types';
import {
  ADMIN,
  type ApiStub,
  clickButton,
  findButton,
  makeQueueItem,
  openPage,
  type Page,
  pageOf,
  pageText,
  Problem,
  REVIEWER,
  stubApi,
  waitFor,
} from '@/testing';

const LIST = 'GET /reviews';
const CLAIM = 'POST /reviews/ver_0002/claim';
const UNTIL = '2099-01-01T00:00:00Z';

const claimBy = ({ id, display_name }: typeof REVIEWER, until = UNTIL) => ({
  account: { id, display_name },
  until,
});
const rows = () => [...document.querySelectorAll<HTMLElement>('.el-table__row')];
const messages = (kind: 'success' | 'error') =>
  [...document.querySelectorAll(`.el-message--${kind}`)].map((item) => item.textContent?.trim());

async function openQueue(...items: ReviewQueueItem[]): Promise<Page & { api: ApiStub }> {
  const api = stubApi({ [LIST]: pageOf(items) });
  const page = await openPage('/reviews', REVIEWER);
  await waitFor(() => expect(rows()).toHaveLength(items.length));
  return { ...page, api };
}

/** 认领的请求发出去了但还没回来；finish 决定什么时候回来、回来什么 */
function holdClaim(api: ApiStub): (reply: unknown) => void {
  let finish: (reply: unknown) => void = () => undefined;
  api.on(CLAIM, () => new Promise((resolve) => (finish = resolve)));
  return (reply) => finish(reply);
}

describe('ReviewQueueView', () => {
  it('点审核先认领，再进这个版本的审核页', async () => {
    const { api, router } = await openQueue(
      makeQueueItem({ reasons: ['new_publisher', 'high_risk'] }),
    );
    expect(pageText()).toContain('新发布者、风险较高');
    api.on(CLAIM, makeQueueItem({ claim: claimBy(REVIEWER) }));
    clickButton('审核');
    await waitFor(() =>
      expect(router.currentRoute.value.path).toBe('/reviews/com.example/douyin-publisher/1.2.0'),
    );
    expect(api.sent(CLAIM)).toHaveLength(1);
  });

  it('自己认领着的可以继续；别人认领着的写明是谁，没有按钮', async () => {
    await openQueue(makeQueueItem({ claim: claimBy(REVIEWER) }));
    expect(findButton('继续审核')).toBeDefined();
    document.body.innerHTML = '';
    await openQueue(makeQueueItem({ claim: claimBy(ADMIN) }));
    const [row] = rows();
    expect(row?.textContent).toContain('郑四');
    expect(row?.querySelector('button')).toBeNull();
  });

  it('刚被别人认领：说明原因，留在队列，列表跟上', async () => {
    const { api, router } = await openQueue(makeQueueItem());
    api.on(CLAIM, new Problem(409, 'REVIEW_CLAIMED'));
    api.on(LIST, pageOf([makeQueueItem({ claim: claimBy(ADMIN) })]));
    clickButton('审核');
    await waitFor(() => expect(pageText()).toContain('别人正在审核这个版本'));
    await waitFor(() => expect(findButton('审核')).toBeUndefined());
    expect(router.currentRoute.value.path).toBe('/reviews');
  });

  it('以前驳回过、发布者已停用的，原因也写清楚', async () => {
    await openQueue(makeQueueItem({ reasons: ['publisher_disabled', 'previously_rejected'] }));
    expect(rows()[0]?.textContent).toContain('发布者已停用、以前被驳回过');
  });

  it('有一行在认领时别的行点不了，免得连点两行认领了两个', async () => {
    const other = makeQueueItem({ version_id: 'ver_0003', version: '1.3.0' });
    const { api } = await openQueue(makeQueueItem(), other);
    const finish = holdClaim(api);
    const buttons = () => rows().map((row) => row.querySelector('button'));
    buttons()[0]?.click();
    await waitFor(() => expect(buttons().map((button) => button?.disabled)).toEqual([true, true]));
    buttons()[1]?.click();
    finish(new Problem(409, 'VERSION_NOT_IN_REVIEW'));
    await waitFor(() =>
      expect(buttons().map((button) => button?.disabled)).toEqual([false, false]),
    );
    expect(api.calls.filter((call) => call.method === 'POST')).toHaveLength(1);
  });
});

describe('认领到期', () => {
  it.each([
    ['别人', ADMIN, undefined],
    ['自己', REVIEWER, '继续审核'],
  ])('%s的认领开着页面时到期：当成没人认领，出来「审核」按钮', async (_, holder, before) => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] });
    vi.setSystemTime('2026-12-23T12:29:52Z');
    await openQueue(makeQueueItem({ claim: claimBy(holder, '2026-12-23T12:30:00Z') }));
    const button = () => rows()[0]?.querySelector('button')?.textContent?.trim();
    expect(button()).toBe(before);
    expect(rows()[0]?.textContent).toContain(holder.display_name);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(button()).toBe('审核');
    expect(rows()[0]?.textContent).not.toContain(holder.display_name);
  });
});

describe('还没认领好就去了别的页面', () => {
  async function leave(): Promise<Page & { api: ApiStub; finish: (reply: unknown) => void }> {
    const { api, ...page } = await openQueue(makeQueueItem());
    const finish = holdClaim(api);
    clickButton('审核');
    await waitFor(() => expect(api.sent(CLAIM)).toHaveLength(1));
    await page.router.push('/account');
    return { ...page, api, finish };
  }

  it('认领成功只弹提示，写明是哪个版本，不再跳走', async () => {
    const { router, finish } = await leave();
    finish(makeQueueItem({ claim: claimBy(REVIEWER) }));
    await waitFor(() => expect(messages('success')).toEqual(['已认领 抖音作品发布 1.2.0']));
    await flushPromises();
    expect(router.currentRoute.value.path).toBe('/account');
  });

  it('没认领成也弹提示，不用再取队列', async () => {
    const { api, router, finish } = await leave();
    finish(new Problem(409, 'REVIEW_CLAIMED'));
    await waitFor(() => expect(messages('error')).toEqual(['别人正在审核这个版本']));
    await flushPromises();
    expect(router.currentRoute.value.path).toBe('/account');
    expect(api.sent(LIST)).toHaveLength(1);
  });
});
