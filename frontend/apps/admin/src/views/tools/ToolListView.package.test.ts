import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter } from 'vue-router';
import { getStoreStatus } from '@/api/store';
import { listTools } from '@/api/tools';
import { ROUTE_NAMES } from '@/router/routes';
import { findByText, flush, mount, probeTableColumns, unmountAll } from '@/testing';
import { page, toolItem, toolProblem } from './fixtures';
import { storeStatus } from './package/packageFixtures';
import ToolListView from './ToolListView.vue';

vi.mock('@/api/tools', async (original) => ({
  ...(await original<typeof import('@/api/tools')>()),
  listTools: vi.fn(),
}));

vi.mock('@/api/store', async (original) => ({
  ...(await original<typeof import('@/api/store')>()),
  getStoreStatus: vi.fn(),
}));

const Blank = { render: () => null };

async function open(permissions: string[]) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/tools/list', name: ROUTE_NAMES.toolList, component: Blank },
      { path: '/tools/store', name: ROUTE_NAMES.toolStore, component: Blank },
      { path: '/tools/:toolId', name: ROUTE_NAMES.toolDetail, component: Blank },
    ],
  });
  await router.push('/tools/list');
  const mounted = mount(ToolListView, {}, { permissions }, { router });
  await flush();
  await flush();
  return { ...mounted, router };
}

function rowOf(root: HTMLElement, name: string): HTMLElement | undefined {
  return [...root.querySelectorAll<HTMLElement>('.el-table__body-wrapper .el-table__row')].find(
    (row) => row.querySelector('.tool-table__name')?.textContent?.trim() === name,
  );
}

function tagsOf(row: HTMLElement | undefined): string[] {
  return [...(row?.querySelectorAll('.el-tag') ?? [])].map((tag) => tag.textContent?.trim() ?? '');
}

const installed = { source: 'store' as const, server_origin: null, last_synced_at: null };

describe('ToolListView with packages from the store', () => {
  beforeEach(() => {
    vi.mocked(getStoreStatus).mockReset().mockResolvedValue(storeStatus());
    vi.mocked(listTools)
      .mockReset()
      .mockResolvedValue(
        page([
          toolItem('mcp', { name: '客户系统' }),
          toolItem('fn', {
            ...installed,
            name: '订单工具',
            type: 'function',
            update_available: true,
          }),
          toolItem('sk', { ...installed, name: '作品发布', type: 'skill', status: 'revoked' }),
        ]),
      );
  });

  afterEach(unmountAll);

  it('marks where a tool came from, newer versions and revoked ones', async () => {
    const { root } = await open(['tool.read', 'tool.manage']);
    expect(tagsOf(rowOf(root, '客户系统'))).toEqual(['正常']);
    expect(tagsOf(rowOf(root, '订单工具'))).toEqual(['仓库', '有新版本', '正常']);
    expect(tagsOf(rowOf(root, '作品发布'))).toEqual(['仓库', '已吊销']);
    const cells = [...(rowOf(root, '作品发布')?.querySelectorAll('td') ?? [])];
    expect(cells.slice(1, 3).map((cell) => cell.textContent?.trim())).toEqual(['技能', '']);
    expect(cells.at(-1)?.textContent?.trim()).toBe('删除');
    expect(findByText('同步', 'button', rowOf(root, '订单工具'))).toBeUndefined();
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('leads to the store for people who may install', async () => {
    const { root, router } = await open(['tool.read', 'tool.install']);
    findByText('安装', 'button', root)?.click();
    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe('ToolStore'));
  });

  it('has no install button when the platform has no store', async () => {
    vi.mocked(getStoreStatus).mockRejectedValue(toolProblem('STORE_NOT_ENABLED', 404));
    const { root } = await open(['tool.read', 'tool.install']);
    expect(getStoreStatus).toHaveBeenCalledTimes(1);
    expect(findByText('安装', 'button', root)).toBeUndefined();
  });

  it('does not ask about the store without tool.install', async () => {
    const { root } = await open(['tool.read', 'tool.manage']);
    expect(getStoreStatus).not.toHaveBeenCalled();
    expect(findByText('安装', 'button', root)).toBeUndefined();
  });
});
