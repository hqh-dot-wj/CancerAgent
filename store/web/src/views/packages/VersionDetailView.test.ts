import { flushPromises } from '@vue/test-utils';
import { describe, expect, it, vi } from 'vitest';
import type { Me, VersionDetail } from '@/api/types';
import { POLL_INTERVAL_MS } from '@/composables/usePolling';
import {
  type ApiStub,
  clickButton,
  DISABLED_OWNER,
  findButton,
  makeBrief,
  makeCheck,
  makeVersion,
  openPage,
  OWNER,
  type Page,
  pageText,
  Problem,
  REVIEWER,
  stubApi,
  waitFor,
} from '@/testing';

const PATH = '/packages/com.example/douyin-publisher/versions/1.2.0';
const NO_CHANGES = { base_version: null, permissions: [], files: [] };

interface Opened extends Page {
  api: ApiStub;
}

async function openVersion(
  overrides: Partial<VersionDetail>,
  me: Me = OWNER,
  query = '',
): Promise<Opened> {
  const api = stubApi({
    [`GET ${PATH}`]: makeVersion(overrides),
    [`GET ${PATH}/changes`]: NO_CHANGES,
  });
  const page = await openPage(`${PATH}${query}`, me);
  await waitFor(() => expect(document.querySelector('.version-facts')).not.toBeNull());
  return { ...page, api };
}

function clickTab(label: string): void {
  const tab = [...document.querySelectorAll<HTMLElement>('.el-tabs__item')].find(
    (item) => item.textContent?.trim() === label,
  );
  tab?.click();
}

/** 确认框里的按钮：和页面上的同名 */
function clickInBox(text: string): void {
  const buttons = document.querySelectorAll<HTMLButtonElement>('.el-message-box button');
  [...buttons].find((button) => button.textContent?.trim() === text)?.click();
}

describe('状态刷新', () => {
  const useClock = () => vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });

  it('检查中隔几秒查一次，有了结果就显示并停下', async () => {
    useClock();
    const { api } = await openVersion({ status: 'checking', manifest: null, permissions: null });
    const loads = () => api.sent(`GET ${PATH}`).length;
    const before = loads();
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS);
    expect(loads()).toBe(before + 1);
    api.on(`GET ${PATH}`, makeVersion({ status: 'in_review' }));
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS);
    expect(pageText()).toContain('待审核');
    const settled = loads();
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS * 5);
    expect(loads()).toBe(settled);
  });

  it.each([
    ['签名中', { status: 'signing' }],
    ['撤回等着生效', { status: 'published', pending_status: 'withdrawn' }],
  ] as const)('%s也查', async (_, overrides) => {
    useClock();
    const { api } = await openVersion(overrides);
    const before = api.sent(`GET ${PATH}`).length;
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS);
    expect(api.sent(`GET ${PATH}`)).toHaveLength(before + 1);
  });

  it('离开页面以后不再查', async () => {
    useClock();
    const { api, router } = await openVersion({ status: 'signing' });
    await router.push('/account');
    await flushPromises();
    const before = api.sent(`GET ${PATH}`).length;
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS * 5);
    expect(api.sent(`GET ${PATH}`)).toHaveLength(before);
  });

  it('定下来的状态不查', async () => {
    useClock();
    const { api } = await openVersion({ status: 'published' });
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS * 5);
    expect(api.sent(`GET ${PATH}`)).toHaveLength(1);
  });
});

describe('结构检查还没通过', () => {
  it('不去取文件和差异，只说明；检查报告里的位置不能点', async () => {
    const finding = { rule: 'MANIFEST_INVALID', level: 'error', file: 'manifest.json' } as const;
    const checks = [makeCheck({ result: 'failed', findings: [{ ...finding, message: '缺 id' }] })];
    const { api } = await openVersion({
      status: 'rejected',
      manifest: null,
      permissions: null,
      checks,
    });
    // 没通过的先看检查报告
    expect(pageText()).toContain('缺 id');
    expect(findButton('manifest.json')).toBeUndefined();
    clickTab('文件');
    await waitFor(() => expect(pageText()).toContain('结构检查通过以后才能看'));
    clickTab('差异');
    await flushPromises();
    expect(api.calls.map((call) => call.path)).toEqual([PATH]);
  });

  it('重新检查通过以后，文件和比较的结果自动出来', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const { api } = await openVersion(
      { status: 'checking', manifest: null, permissions: null },
      REVIEWER,
      '?tab=files',
    );
    expect(api.sent(`GET ${PATH}/files`)).toEqual([]);
    api.on(`GET ${PATH}`, makeVersion());
    api.on(`GET ${PATH}/files`, [{ path: 'SKILL.md', size: 4, is_text: true }]);
    api.on(`GET ${PATH}/file`, { path: 'SKILL.md', size: 4, is_text: true, text: '正文' });
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS);
    await waitFor(() =>
      expect(document.querySelector('.file-browser .code-view')?.textContent).toContain('正文'),
    );
    expect(api.sent(`GET ${PATH}/changes`)).toHaveLength(1);
  });
});

describe('能做的操作', () => {
  const ACTIONS = ['审核', '重新检查', '撤回', '恢复', '吊销'];
  const shown = () => ACTIONS.filter((action) => findButton(action) !== undefined);

  it.each([
    ['发布者、已发布', OWNER, { status: 'published' }, ['撤回']],
    ['发布者、已撤回', OWNER, { status: 'withdrawn' }, ['恢复']],
    ['发布者、待审核', OWNER, { status: 'in_review' }, []],
    ['停用的发布者、已发布', DISABLED_OWNER, { status: 'published' }, []],
    ['仓库人员、未通过', REVIEWER, { status: 'rejected' }, ['重新检查']],
    ['仓库人员、待审核', REVIEWER, { status: 'in_review' }, ['审核', '重新检查']],
    ['仓库人员、已发布', REVIEWER, { status: 'published' }, ['撤回', '吊销']],
    ['仓库人员、签名中', REVIEWER, { status: 'signing' }, ['吊销']],
    [
      '仓库人员、撤回等着生效',
      REVIEWER,
      { status: 'published', pending_status: 'withdrawn' },
      ['吊销'],
    ],
    ['仓库人员、吊销等着生效', REVIEWER, { status: 'published', pending_status: 'revoked' }, []],
    ['仓库人员、已吊销', REVIEWER, { status: 'revoked' }, []],
  ] as const)('%s', async (_, me, overrides, expected) => {
    await openVersion(overrides, me);
    expect(shown()).toEqual(expected);
  });

  it('撤回要先确认，写明后果；取消就不提交', async () => {
    const { api } = await openVersion({ status: 'published' });
    const route = `POST ${PATH}/withdraw`;
    api.on(route, makeBrief({ status: 'published', pending_status: 'withdrawn' }));
    clickButton('撤回');
    await waitFor(() => expect(pageText()).toContain('撤回后平台不能再新装这个版本'));
    clickInBox('取消');
    await waitFor(() => expect(document.querySelector('.el-message-box')).toBeNull());
    expect(api.sent(route)).toEqual([]);

    clickButton('撤回');
    await waitFor(() => expect(document.querySelector('.el-message-box')).not.toBeNull());
    api.on(`GET ${PATH}`, makeVersion({ status: 'published', pending_status: 'withdrawn' }));
    clickInBox('撤回');
    await waitFor(() => expect(pageText()).toContain('撤回中'));
    expect(api.sent(route)).toHaveLength(1);
  });

  it('重新检查别人正在审的版本：说明原因，状态不变', async () => {
    const { api } = await openVersion({ status: 'in_review' }, REVIEWER);
    api.on('POST /reviews/ver_0002/recheck', new Problem(409, 'REVIEW_CLAIMED'));
    clickButton('重新检查');
    await waitFor(() => expect(document.querySelector('.el-message-box')).not.toBeNull());
    clickInBox('重新检查');
    await waitFor(() => expect(pageText()).toContain('别人正在审核这个版本'));
    expect(pageText()).toContain('待审核');
  });
});

it('操作以后重新加载失败：旧的内容还在，弹一次提示', async () => {
  const { api } = await openVersion({ status: 'in_review' }, REVIEWER);
  api.on('POST /reviews/ver_0002/recheck', makeBrief({ status: 'checking' }));
  api.on(`GET ${PATH}`, new Problem(500, 'STORE_INTERNAL_ERROR'));
  clickButton('重新检查');
  await waitFor(() => expect(document.querySelector('.el-message-box')).not.toBeNull());
  clickInBox('重新检查');
  const errors = () => [...document.querySelectorAll('.el-message--error')];
  await waitFor(() => expect(errors().map((item) => item.textContent)).toEqual(['服务器出错了']));
  expect(document.querySelector('.version-facts')?.textContent).toContain('待审核');
  expect(document.querySelector('.version-content')).not.toBeNull();
});

describe('和上一个已发布版本比', () => {
  it('没有更早的版本时，权限变化整块不显示', async () => {
    const { api } = await openVersion({}, REVIEWER);
    await waitFor(() => expect(api.sent(`GET ${PATH}/changes`)).toHaveLength(1));
    await flushPromises();
    expect(pageText()).not.toContain('相比的权限变化');
  });

  it('比较失败时说明原因，能重试；权限和清单照常显示', async () => {
    const api = stubApi({
      [`GET ${PATH}`]: makeVersion(),
      [`GET ${PATH}/changes`]: new Problem(500, 'STORE_INTERNAL_ERROR'),
    });
    await openPage(PATH, REVIEWER);
    await waitFor(() => expect(pageText()).toContain('服务器出错了'));
    expect(pageText()).toContain('open.example.test');
    api.on(`GET ${PATH}/changes`, { ...NO_CHANGES, base_version: '1.1.0' });
    clickButton('重试');
    await waitFor(() => expect(pageText()).toContain('和 1.1.0 相比的权限变化'));
    expect(pageText()).toContain('权限没有变化');
  });
});

describe('加载不出来', () => {
  it('不存在的版本只说明，不给重试', async () => {
    stubApi({ [`GET ${PATH}`]: new Problem(404, 'VERSION_NOT_FOUND') });
    await openPage(PATH, OWNER);
    await waitFor(() => expect(pageText()).toContain('版本不存在'));
    expect(findButton('重试')).toBeUndefined();
  });

  it('接口路径本身不存在（HTTP_404）不能说成版本不存在', async () => {
    stubApi({ [`GET ${PATH}`]: new Problem(404, 'HTTP_404') });
    await openPage(PATH, OWNER);
    await waitFor(() => expect(pageText()).toContain('接口不存在'));
    expect(pageText()).not.toContain('版本不存在');
    expect(findButton('重试')).toBeDefined();
  });
});
