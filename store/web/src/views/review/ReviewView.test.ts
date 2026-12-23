import { flushPromises } from '@vue/test-utils';
import { describe, expect, it, vi } from 'vitest';
import type { VersionDetail } from '@/api/types';
import {
  ADMIN,
  type ApiStub,
  clickButton,
  fillInput,
  findButton,
  makeBrief,
  makeQueueItem,
  makeVersion,
  openPage,
  type Page,
  pageOf,
  pageText,
  Problem,
  REVIEWER,
  stubApi,
  waitFor,
} from '@/testing';
import { signInAgain } from '@/testing/flows';

const PATH = '/reviews/com.example/douyin-publisher/1.2.0';
const VERSION = '/packages/com.example/douyin-publisher/versions/1.2.0';
const APPROVE = 'POST /reviews/ver_0002/approve';
const REJECT = 'POST /reviews/ver_0002/reject';
const CLAIM = 'POST /reviews/ver_0002/claim';
const CHECKLIST = [
  'all_files_read',
  'no_hostile_instructions',
  'code_matches_description',
  'domains_declared',
  'no_hardcoded_secrets',
  'side_effects_declared',
];

function claimBy(me: typeof REVIEWER, until = '2099-01-01T00:00:00Z'): VersionDetail['claim'] {
  return { account: { id: me.id, display_name: me.display_name }, until };
}

async function openReview(
  claim: VersionDetail['claim'] = claimBy(REVIEWER),
): Promise<ApiStub & Page> {
  const api = stubApi({
    [`GET ${VERSION}`]: makeVersion({ claim }),
    [`GET ${VERSION}/changes`]: { base_version: null, permissions: [], files: [] },
    'GET /reviews': pageOf([]),
    [APPROVE]: makeBrief({ status: 'signing' }),
    [REJECT]: makeBrief({ status: 'rejected' }),
  });
  const page = await openPage(PATH, REVIEWER);
  await waitFor(() => expect(boxes()).toHaveLength(CHECKLIST.length));
  return { ...api, ...page };
}

function boxes(): HTMLInputElement[] {
  return [...document.querySelectorAll<HTMLInputElement>('.review-panel input[type="checkbox"]')];
}

/** 一项一项地点，和人的操作一样 */
async function tick(items: HTMLInputElement[]): Promise<void> {
  for (const box of items) {
    box.click();
    await flushPromises();
  }
}

const isDisabled = (text: string) => findButton(text)?.disabled;
const commentText = () => document.querySelector<HTMLTextAreaElement>('[name="comment"]')?.value;
const tickedCount = () => boxes().filter((box) => box.checked).length;

describe('审核清单', () => {
  it('没勾全不能通过，勾全了才能；去掉一项又不能了', async () => {
    const api = await openReview();
    const items = boxes();
    expect(isDisabled('通过')).toBe(true);
    for (const box of items.slice(0, -1)) {
      await tick([box]);
      expect(isDisabled('通过')).toBe(true);
    }
    await tick(items.slice(-1));
    expect(isDisabled('通过')).toBe(false);
    await tick(items.slice(0, 1));
    expect(isDisabled('通过')).toBe(true);
    expect(api.sent(APPROVE)).toEqual([]);
  });

  it('通过时把六项和意见一起提交，然后回到队列', async () => {
    const api = await openReview();
    await tick(boxes());
    fillInput('comment', ' 文件都看过 ');
    await flushPromises();
    clickButton('通过');
    await waitFor(() => expect(api.sent('GET /reviews')).toHaveLength(1));
    const body = api.sent(APPROVE)[0]?.body as { checklist: string[]; comment: string };
    expect([...body.checklist].sort()).toEqual([...CHECKLIST].sort());
    expect(body.comment).toBe('文件都看过');
    expect(pageText()).toContain('暂无待审核的版本');
  });

  it('驳回一定要写意见，不用勾清单；只写空格不算', async () => {
    const api = await openReview();
    expect(isDisabled('驳回')).toBe(true);
    fillInput('comment', '   ');
    await flushPromises();
    expect(isDisabled('驳回')).toBe(true);
    fillInput('comment', '说明里没写会访问的域名');
    await flushPromises();
    clickButton('驳回');
    await waitFor(() => expect(api.sent('GET /reviews')).toHaveLength(1));
    expect(api.sent(REJECT)[0]?.body).toEqual({ comment: '说明里没写会访问的域名' });
  });
});

describe('认领', () => {
  it('没人认领的先认领：清单不能勾，也没有通过和驳回', async () => {
    const api = await openReview(null);
    expect(boxes().every((box) => box.disabled)).toBe(true);
    expect(findButton('通过')).toBeUndefined();
    expect(findButton('驳回')).toBeUndefined();
    api.on(CLAIM, makeQueueItem());
    api.on(`GET ${VERSION}`, makeVersion({ claim: claimBy(REVIEWER) }));
    clickButton('认领');
    await waitFor(() => expect(findButton('通过')).toBeDefined());
    expect(boxes().some((box) => box.disabled)).toBe(false);
  });

  it('认领以后重新加载失败：内容还在，弹一次提示', async () => {
    const api = await openReview(null);
    api.on(CLAIM, makeQueueItem());
    api.on(`GET ${VERSION}`, new Problem(500, 'STORE_INTERNAL_ERROR'));
    clickButton('认领');
    const errors = () =>
      [...document.querySelectorAll('.el-message--error')].map((item) => item.textContent?.trim());
    await waitFor(() => expect(errors()).toEqual(['服务器出错了']));
    expect(boxes()).toHaveLength(CHECKLIST.length);
  });

  it('别人认领着的只能看，写明是谁', async () => {
    await openReview(claimBy(ADMIN));
    expect(pageText()).toContain('郑四 正在审核');
    for (const action of ['认领', '通过', '驳回']) {
      expect(findButton(action), action).toBeUndefined();
    }
  });

  it('电脑的钟快了：自己刚认领的不当成过期，照样能提交', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    // 服务器是 04:00，认领到 04:30；这台电脑快 31 分钟
    vi.setSystemTime('2026-12-23T04:31:00Z');
    const api = await openReview(claimBy(REVIEWER, '2026-12-23T04:30:00Z'));
    await tick(boxes());
    expect(isDisabled('通过')).toBe(false);
    clickButton('通过');
    await waitFor(() => expect(api.sent(APPROVE)).toHaveLength(1));
  });

  it('别人的认领到时间了，不用刷新就能认领', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] });
    vi.setSystemTime('2026-12-23T04:00:00Z');
    await openReview(claimBy(ADMIN, '2026-12-23T04:00:08Z'));
    expect(findButton('认领')).toBeUndefined();
    await vi.advanceTimersByTimeAsync(10_000);
    expect(findButton('认领')).toBeDefined();
  });

  it('提交时后端说认领过期了：说明原因，留在这一页重新认领，勾的、写的都在', async () => {
    const api = await openReview();
    api.on(APPROVE, new Problem(409, 'REVIEW_NOT_CLAIMED'));
    await tick(boxes());
    fillInput('comment', '文件都看过');
    await flushPromises();
    api.on(`GET ${VERSION}`, makeVersion({ claim: null }));
    clickButton('通过');
    await waitFor(() => expect(pageText()).toContain('认领已经过期'));
    await waitFor(() => expect(findButton('认领')).toBeDefined());
    expect(findButton('通过')).toBeUndefined();
    expect(boxes().every((box) => box.checked && box.disabled)).toBe(true);
    expect(commentText()).toBe('文件都看过');
    expect(api.sent('GET /reviews')).toEqual([]);
  });

  it('版本已经不在待审核：只剩内容，没有清单', async () => {
    stubApi({
      [`GET ${VERSION}`]: makeVersion({ status: 'published' }),
      [`GET ${VERSION}/changes`]: { base_version: null, permissions: [], files: [] },
    });
    await openPage(PATH, REVIEWER);
    await waitFor(() => expect(pageText()).toContain('已发布'));
    expect(document.querySelector('.review-panel')).toBeNull();
  });
});

describe('写到一半的审核', () => {
  const NOTE = '第 40 行会访问的域名，说明里没有写';

  /** 勾两项、写好意见，提交时会话过期，到了登录页 */
  async function expireHalfway(): Promise<ApiStub & Page> {
    const page = await openReview();
    page.on('GET /me', new Problem(401, 'UNAUTHENTICATED'));
    page.on(REJECT, new Problem(401, 'UNAUTHENTICATED'));
    await tick(boxes().slice(0, 2));
    fillInput('comment', NOTE);
    await flushPromises();
    clickButton('驳回');
    await waitFor(() => expect(page.router.currentRoute.value.path).toBe('/login'));
    return page;
  }

  it('会话过期：重新登录回到这一页，勾的、写的都还在；提交成功以后清掉', async () => {
    const page = await expireHalfway();
    await signInAgain(page, REVIEWER);
    await waitFor(() => expect(boxes()).toHaveLength(CHECKLIST.length));
    expect(commentText()).toBe(NOTE);
    expect(tickedCount()).toBe(2);

    page.on(REJECT, makeBrief({ status: 'rejected' }));
    clickButton('驳回');
    await waitFor(() => expect(page.router.currentRoute.value.path).toBe('/reviews'));
    expect(page.sent(REJECT).at(-1)?.body).toEqual({ comment: NOTE });
    await page.router.push(PATH);
    await waitFor(() => expect(boxes()).toHaveLength(CHECKLIST.length));
    expect(commentText()).toBe('');
    expect(tickedCount()).toBe(0);
  });

  it('换了一个人登录：看不到上一个人写的', async () => {
    const page = await expireHalfway();
    page.on(`GET ${VERSION}`, makeVersion({ claim: claimBy(ADMIN) }));
    await signInAgain(page, ADMIN);
    await waitFor(() => expect(boxes()).toHaveLength(CHECKLIST.length));
    expect(commentText()).toBe('');
    expect(tickedCount()).toBe(0);
  });

  it('自己退出的不留，再登录是空的', async () => {
    const page = await openReview();
    page.on('POST /auth/logout', () => undefined);
    fillInput('comment', NOTE);
    await flushPromises();
    await page.router.push('/account');
    await waitFor(() => expect(findButton('退出登录')).toBeDefined());
    clickButton('退出登录');
    await waitFor(() => expect(page.router.currentRoute.value.path).toBe('/login'));
    await signInAgain(page, REVIEWER);
    await waitFor(() => expect(page.router.currentRoute.value.path).toBe('/reviews'));
    await page.router.push(PATH);
    await waitFor(() => expect(boxes()).toHaveLength(CHECKLIST.length));
    expect(commentText()).toBe('');
  });
});
