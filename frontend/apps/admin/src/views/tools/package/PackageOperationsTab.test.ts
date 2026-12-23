import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getToolPackage } from '@/api/packages';
import { listToolOperations } from '@/api/toolBindings';
import { listToolCatalog } from '@/api/tools';
import { findByText, flush, mount, probeTableColumns, unmountAll } from '@/testing';
import { drawer } from '../../models/shared/fixtures';
import { catalogOp, toolProblem } from '../fixtures';
import { packageTool, permissions, skillTool, toolPackage } from './packageFixtures';
import PackageOperationsTab from './PackageOperationsTab.vue';

vi.mock('@/api/packages', async (original) => ({
  ...(await original<typeof import('@/api/packages')>()),
  getToolPackage: vi.fn(),
}));

vi.mock('@/api/tools', async (original) => ({
  ...(await original<typeof import('@/api/tools')>()),
  listToolCatalog: vi.fn(),
}));

vi.mock('@/api/toolBindings', async (original) => ({
  ...(await original<typeof import('@/api/toolBindings')>()),
  listToolOperations: vi.fn(),
}));

async function open(permissionCodes: string[], tool = packageTool('t1')) {
  const mounted = mount(PackageOperationsTab, { tool }, { permissions: permissionCodes });
  await flush();
  await flush();
  return mounted;
}

function rows(root: HTMLElement): string[][] {
  return [...root.querySelectorAll('.el-table__body tr')].map((row) =>
    [...row.querySelectorAll('td')].map((cell) => cell.textContent?.trim() ?? ''),
  );
}

describe('PackageOperationsTab', () => {
  beforeEach(() => {
    vi.mocked(getToolPackage).mockReset().mockResolvedValue(toolPackage());
    vi.mocked(listToolCatalog)
      .mockReset()
      .mockResolvedValue([
        catalogOp('query', { description: '按订单号查询' }),
        catalogOp('refund', { description: '退款' }),
      ]);
    vi.mocked(listToolOperations).mockReset().mockResolvedValue([]);
  });

  afterEach(unmountAll);

  it('lists the operations read-only and opens the definition of one', async () => {
    const { root } = await open(['tool.read', 'tool.manage']);
    expect(rows(root)).toEqual([
      ['query', '按订单号查询', '无副作用'],
      ['refund', '退款', '有副作用'],
    ]);
    expect(root.querySelector('.el-switch')).toBeNull();
    expect(probeTableColumns().failures).toEqual([]);
    findByText('refund', 'button', root)?.click();
    await flush();
    expect(drawer().textContent).toContain('refund');
    expect(findByText('通过', 'button', drawer())).toBeUndefined();
  });

  it('still names them to readers while the tool is disabled', async () => {
    const { root } = await open(['tool.read'], packageTool('t1', { status: 'disabled' }));
    expect(listToolCatalog).not.toHaveBeenCalled();
    expect(rows(root)).toEqual([
      ['query', '', '无副作用'],
      ['refund', '', '有副作用'],
    ]);
    expect(findByText('refund', 'button', root)).toBeUndefined();
    expect(root.querySelector('.el-alert')).toBeNull();
  });

  it('lists the scripts of a skill without a definition to open', async () => {
    const actions = [{ name: 'publish', side_effect: true }];
    vi.mocked(getToolPackage).mockResolvedValue(
      toolPackage({ type: 'skill', permissions: permissions({ actions }) }),
    );
    vi.mocked(listToolCatalog).mockResolvedValue([catalogOp('publish', { description: '发布' })]);
    const { root } = await open(['tool.read', 'tool.manage'], skillTool('t2'));
    expect(rows(root)).toEqual([['publish', '发布', '有副作用']]);
    expect(findByText('publish', 'button', root)).toBeUndefined();
  });

  it('reads the definitions again when the version changes', async () => {
    const { root, props } = await open(['tool.read', 'tool.manage']);
    const actions = [
      { name: 'query', side_effect: false },
      { name: 'cancel', side_effect: true },
    ];
    vi.mocked(getToolPackage).mockResolvedValue(
      toolPackage({ version: '1.1.0', permissions: permissions({ actions }) }),
    );
    vi.mocked(listToolCatalog).mockResolvedValue([
      catalogOp('query', { description: '按订单号或手机号查询' }),
      catalogOp('cancel', { description: '取消订单' }),
    ]);
    props.tool = packageTool('t1', {}, { version: '1.1.0' });
    await vi.waitFor(() =>
      expect(rows(root)).toEqual([
        ['query', '按订单号或手机号查询', '无副作用'],
        ['cancel', '取消订单', '有副作用'],
      ]),
    );
  });

  it('describes them to readers once the tool is enabled', async () => {
    const { root, props } = await open(['tool.read'], packageTool('t1', { status: 'disabled' }));
    vi.mocked(listToolOperations).mockResolvedValue([
      {
        operation: 'query',
        title: '',
        description: '按订单号查询',
        input_schema: { type: 'object' },
        output_schema: null,
        side_effect: false,
        timeout_ms: 30000,
      },
    ]);
    props.tool = packageTool('t1', { status: 'enabled' });
    await vi.waitFor(() => expect(rows(root)[0]).toEqual(['query', '按订单号查询', '无副作用']));
  });

  it('says why the definitions could not be read, and reads them again', async () => {
    vi.mocked(listToolCatalog).mockRejectedValueOnce(toolProblem('TOOLHUB_UNINITIALIZED', 503));
    const { root } = await open(['tool.read', 'tool.manage']);
    expect(rows(root)).toEqual([
      ['query', '', '无副作用'],
      ['refund', '', '有副作用'],
    ]);
    expect(root.querySelector('.el-alert__title')?.textContent).toBe('工具中心尚未完成初始化');
    findByText('重试', 'button', root)?.click();
    await vi.waitFor(() => expect(rows(root)[1]).toEqual(['refund', '退款', '有副作用']));
    expect(root.querySelector('.el-alert')).toBeNull();
    expect(getToolPackage).toHaveBeenCalledTimes(1);
  });

  it('offers one retry when nothing could be read', async () => {
    vi.mocked(getToolPackage).mockRejectedValueOnce(toolProblem('INTERNAL_ERROR', 500));
    vi.mocked(listToolCatalog).mockRejectedValueOnce(toolProblem('INTERNAL_ERROR', 500));
    const { root } = await open(['tool.read', 'tool.manage']);
    expect([...root.querySelectorAll('button')].map((item) => item.textContent?.trim())).toEqual([
      '重试',
    ]);
    findByText('重试', 'button', root)?.click();
    await vi.waitFor(() => expect(rows(root)[0]).toEqual(['query', '按订单号查询', '无副作用']));
  });
});
