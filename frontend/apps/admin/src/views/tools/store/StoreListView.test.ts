import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter } from 'vue-router';
import { getStoreStatus, listStorePackages, requestStoreSync } from '@/api/store';
import { ROUTE_NAMES } from '@/router/routes';
import { findByText, flush, mount, probeTableColumns, typeInto, unmountAll } from '@/testing';
import { messageTexts, optionTexts, pickOption } from '../../models/shared/fixtures';
import { page, SYNCED_AT, toolProblem } from '../fixtures';
import { SKILL_ID, storeItem, storeStatus } from '../package/packageFixtures';
import StoreListView from './StoreListView.vue';

vi.mock('@/api/store', async (original) => ({
  ...(await original<typeof import('@/api/store')>()),
  getStoreStatus: vi.fn(),
  listStorePackages: vi.fn(),
  requestStoreSync: vi.fn(),
}));

const READER = ['tool.read'];
const INSTALLER = ['tool.read', 'tool.install'];
const Blank = { render: () => null };

async function open(permissions = INSTALLER) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/tools/store', name: ROUTE_NAMES.toolStore, component: Blank },
      {
        path: '/tools/store/:namespace/:name',
        name: ROUTE_NAMES.toolStorePackage,
        component: Blank,
      },
      { path: '/tools/:toolId', name: ROUTE_NAMES.toolDetail, component: Blank },
    ],
  });
  await router.push('/tools/store');
  const mounted = mount(StoreListView, {}, { permissions }, { router });
  await flush();
  await flush();
  return { ...mounted, router };
}

function rows(root: HTMLElement): string[][] {
  return [...root.querySelectorAll('.el-table__body tr')].map((row) =>
    [...row.querySelectorAll('td')].map((cell) => cell.textContent?.trim() ?? ''),
  );
}

function syncText(root: HTMLElement): string {
  return root.querySelector('.sync-status__state')?.textContent?.trim() ?? '';
}

function syncButton(root: HTMLElement): HTMLButtonElement | undefined {
  return findByText('立即同步', 'button', root) as HTMLButtonElement | undefined;
}

function syncing(root: HTMLElement): boolean | undefined {
  return syncButton(root)?.classList.contains('is-loading');
}

/** 状态的悬停层：ElPopover 挂载时就在 body 里 */
function popover(): string {
  return document.querySelector('.sync-status__detail')?.textContent?.trim() ?? '';
}

async function hover(root: HTMLElement): Promise<void> {
  root
    .querySelector('.sync-status__state')
    ?.dispatchEvent(new MouseEvent('mouseenter', { bubbles: true }));
  await vi.waitFor(() => expect(popover()).not.toBe(''));
}

describe('StoreListView', () => {
  beforeEach(() => {
    vi.mocked(getStoreStatus).mockReset().mockResolvedValue(storeStatus());
    vi.mocked(requestStoreSync).mockReset();
    vi.mocked(listStorePackages)
      .mockReset()
      .mockResolvedValue(
        page([
          storeItem('com.example/orders', {
            installed: { tool_id: 't1', version: '1.0.0' },
            update_available: true,
          }),
          storeItem(SKILL_ID, {
            type: 'skill',
            display_name: '作品发布',
            risk: 'L2',
            has_icon: true,
            installed: { tool_id: 't2', version: '1.1.0' },
          }),
          storeItem('com.example/draft', {
            display_name: '草稿',
            latest_version: null,
            risk: null,
          }),
        ]),
      );
  });

  afterEach(() => {
    vi.useRealTimers();
    unmountAll();
  });

  it('says so when the platform has no store, and does not ask for packages', async () => {
    vi.mocked(getStoreStatus).mockRejectedValue(toolProblem('STORE_NOT_ENABLED', 404));
    const { root } = await open();
    expect(root.textContent).toContain('没有启用仓库');
    expect(root.querySelector('.el-table')).toBeNull();
    expect(syncButton(root)).toBeUndefined();
    expect(listStorePackages).not.toHaveBeenCalled();
  });

  it('offers a retry when the status cannot be read', async () => {
    vi.mocked(getStoreStatus)
      .mockRejectedValueOnce(toolProblem('INTERNAL_ERROR', 500))
      .mockResolvedValue(storeStatus());
    const { root } = await open();
    expect(root.textContent).toContain('加载失败');
    findByText('重试', 'button', root)?.click();
    await vi.waitFor(() => expect(rows(root)).toHaveLength(3));
  });

  it('lists the packages with type, risk, version and whether they are installed', async () => {
    const { root } = await open();
    const headers = [...root.querySelectorAll('.el-table__header th')].map((cell) =>
      cell.textContent?.trim(),
    );
    expect(headers).toEqual(['名称', '发布者', '类型', '风险等级', '最新版本', '发布时间', '状态']);
    const [orders, skill, draft] = rows(root);
    expect(orders?.[0]).toContain('订单工具');
    expect(orders?.[0]).toContain('查询订单、退款');
    expect(orders?.slice(1, 5)).toEqual(['示例公司', '函数', 'L1', '1.1.0']);
    expect([orders?.at(-1), skill?.at(-1), draft?.at(-1)]).toEqual(['有新版本', '已安装', '']);
    expect(draft?.slice(3, 5)).toEqual(['—', '—']);
    expect(root.textContent).toContain('共 3 条');
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('loads icons through the platform and links to the package page', async () => {
    const { root, router } = await open();
    const icons = [...root.querySelectorAll('.package-icon')];
    expect(icons.map((icon) => icon.querySelector('img')?.getAttribute('src') ?? '')).toEqual([
      '',
      '/api/admin/v1/store/packages/com.example/publish/versions/1.1.0/icon',
      '',
    ]);
    icons[1]?.querySelector('img')?.dispatchEvent(new Event('error'));
    await flush();
    expect(icons[1]?.querySelector('img')).toBeNull();
    expect(icons[1]?.querySelector('.package-icon__placeholder')).not.toBeNull();

    findByText('作品发布', 'a', root)?.click();
    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe('ToolStorePackage'));
    expect(router.currentRoute.value.params).toEqual({ namespace: 'com.example', name: 'publish' });
  });

  it('filters by name, type and risk', async () => {
    const { root } = await open();
    const type = root.querySelector('.store-list__type');
    expect(optionTexts(type)).toEqual(['函数', '技能']);
    await pickOption(type, '技能');
    await pickOption(root.querySelector('.store-list__risk'), 'L2');
    const input = root.querySelector<HTMLInputElement>('.filter-bar input') as HTMLInputElement;
    typeInto(input, ' 发布 ');
    input.dispatchEvent(new Event('change', { bubbles: true }));
    await flush();
    expect(listStorePackages).toHaveBeenLastCalledWith({
      q: '发布',
      type: 'skill',
      risk: 'L2',
      cursor: undefined,
    });
  });

  it.each([
    ['failed', '同步失败', 'el-tag--danger'],
    ['expired', '目录已过期', 'el-tag--danger'],
    ['never', '还没有同步', 'el-tag--info'],
  ] as const)('names the %s state in a few words', async (health, text, tone) => {
    vi.mocked(getStoreStatus).mockResolvedValue(storeStatus({ health }));
    const { root } = await open();
    expect(syncText(root)).toBe(text);
    expect(root.querySelector('.sync-status__state .el-tag')?.classList.contains(tone)).toBe(true);
  });

  it('explains the state on hover: reason, times and recent revocations', async () => {
    vi.mocked(getStoreStatus).mockResolvedValue(
      storeStatus({
        health: 'failed',
        last_error_code: 'STORE_UNREACHABLE',
        last_error_message: '连接超时',
        recent_revocations: [
          {
            tool_id: 't9',
            tool_name: '旧工具',
            version: '0.9.0',
            reason: 'malicious',
            note: '会外传数据',
            revoked_at: SYNCED_AT,
            current: true,
          },
        ],
      }),
    );
    const { root } = await open(READER);
    await hover(root);
    const text = popover();
    expect(text).toContain('连不上仓库：连接超时');
    expect(text).toContain('上次成功');
    expect(text).toContain('有效期至');
    expect(text).toContain('旧工具');
    expect(text).toContain('0.9.0');
    expect(text).toContain('恶意：会外传数据');
  });

  it('hides the sync button without tool.install', async () => {
    const { root } = await open(READER);
    expect(syncText(root)).toContain('目录更新于');
    expect(syncButton(root)).toBeUndefined();
  });

  it('syncs: busy until the run ends, then reloads the packages', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const { root } = await open();
    vi.mocked(requestStoreSync).mockResolvedValue(storeStatus({ syncing: true }));
    vi.mocked(getStoreStatus)
      // 投递了，后台任务还没开始
      .mockResolvedValueOnce(storeStatus())
      .mockResolvedValueOnce(storeStatus({ syncing: true }))
      .mockResolvedValue(storeStatus({ last_attempt_at: '2026-12-20T07:00:00Z' }));
    syncButton(root)?.click();
    await flush();
    expect(syncing(root)).toBe(true);

    for (const poll of ['not started', 'running']) {
      await vi.advanceTimersByTimeAsync(2000);
      expect(syncing(root), poll).toBe(true);
    }
    expect(listStorePackages).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(2000);
    await flush();
    expect(syncing(root)).toBe(false);
    expect(listStorePackages).toHaveBeenCalledTimes(2);
  });

  it('measures the requested run against the newest record, not the one on the page', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const { root } = await open();
    // 页面开着的时候，定时任务又同步过一次
    const latest = { last_attempt_at: '2026-12-20T07:00:00Z' };
    vi.mocked(requestStoreSync).mockResolvedValue(storeStatus({ ...latest, syncing: true }));
    vi.mocked(getStoreStatus)
      .mockResolvedValueOnce(storeStatus(latest))
      .mockResolvedValue(storeStatus({ last_attempt_at: '2026-12-20T08:00:00Z' }));
    syncButton(root)?.click();
    await flush();
    await vi.advanceTimersByTimeAsync(2000);
    expect(syncing(root)).toBe(true);
    await vi.advanceTimersByTimeAsync(2000);
    await flush();
    expect(syncing(root)).toBe(false);
    expect(listStorePackages).toHaveBeenCalledTimes(2);
  });

  it('waits for a run that was already going when the page opened', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    vi.mocked(getStoreStatus)
      .mockResolvedValueOnce(storeStatus({ syncing: true }))
      .mockResolvedValue(storeStatus());
    const { root } = await open();
    expect(syncing(root)).toBe(true);
    await vi.advanceTimersByTimeAsync(2000);
    await flush();
    expect(syncing(root)).toBe(false);
    expect(listStorePackages).toHaveBeenCalledTimes(2);
  });

  it('tells why a sync could not be requested', async () => {
    vi.mocked(requestStoreSync).mockRejectedValue(toolProblem('STORE_SYNC_UNAVAILABLE', 503));
    const { root } = await open();
    syncButton(root)?.click();
    await vi.waitFor(() => expect(messageTexts()).toContain('没能发起同步，请稍后再试'));
    expect(syncing(root)).toBe(false);
  });
});
