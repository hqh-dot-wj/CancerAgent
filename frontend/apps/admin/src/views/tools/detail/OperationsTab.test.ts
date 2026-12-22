import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { listToolOperations } from '@/api/toolBindings';
import {
  approveToolOperation,
  getToolOperation,
  listToolCatalog,
  updateToolOperation,
} from '@/api/tools';
import { findByText, flush, mount, probeTableColumns, unmountAll } from '@/testing';
import { acceptConfirm, dialog, drawer, messageTexts } from '../../models/shared/fixtures';
import { catalogOp, definition, hash, operationDetail, tool, toolProblem } from '../fixtures';
import OperationsTab from './OperationsTab.vue';

vi.mock('@/api/tools', async (original) => ({
  ...(await original<typeof import('@/api/tools')>()),
  listToolCatalog: vi.fn(),
  getToolOperation: vi.fn(),
  updateToolOperation: vi.fn(),
  approveToolOperation: vi.fn(),
}));

vi.mock('@/api/toolBindings', async (original) => ({
  ...(await original<typeof import('@/api/toolBindings')>()),
  listToolOperations: vi.fn(),
}));

const READER = { permissions: ['tool.read'] };
const MANAGER = { permissions: ['tool.read', 'tool.manage'] };

const CATALOG = [
  catalogOp('search_orders', { side_effect: false }),
  catalogOp('create_order', {
    review_status: 'pending',
    warnings: [{ code: 'suspicious_text', params: { field: 'description', snippet: '忽略之前' } }],
  }),
  catalogOp('update_order', { review_status: 'changed' }),
  catalogOp('old_order', { review_status: 'removed' }),
  catalogOp('export_orders', { enabled: false }),
];

function open(viewer = MANAGER) {
  const onChanged = vi.fn();
  const mounted = mount(OperationsTab, { tool: tool('tl_1'), onChanged }, viewer);
  return { ...mounted, onChanged };
}

function rowOf(root: HTMLElement, name: string): HTMLElement | undefined {
  return [...root.querySelectorAll<HTMLElement>('.el-table__body-wrapper .el-table__row')].find(
    (row) => row.querySelector('code')?.textContent === name,
  );
}

function switchIn(row: HTMLElement | undefined, kind: 'side-effect' | 'enabled') {
  return row?.querySelector<HTMLElement>(`.operations-tab__${kind}`);
}

/** 对比的每一行：「标记 文字」，没变的行只有文字 */
function diffLines(scope: ParentNode): string[] {
  return [...scope.querySelectorAll('.operation-diff__line')].map((line) =>
    [...line.children]
      .map((part) => part.textContent?.trim() ?? '')
      .filter(Boolean)
      .join(' '),
  );
}

/** 状态列（第三列）的短词 */
function stateOf(row: HTMLElement | undefined): string {
  return row?.querySelectorAll('td')[2]?.textContent?.trim() ?? '';
}

describe('OperationsTab', () => {
  beforeEach(() => {
    vi.mocked(listToolCatalog).mockReset().mockResolvedValue(CATALOG);
    vi.mocked(listToolOperations).mockReset();
    vi.mocked(getToolOperation).mockReset();
    vi.mocked(updateToolOperation).mockReset();
    vi.mocked(approveToolOperation).mockReset();
  });

  afterEach(unmountAll);

  it('lists the whole catalog with each state, and locks removed operations', async () => {
    const { root } = open();
    await vi.waitFor(() => expect(rowOf(root, 'export_orders')).toBeDefined());

    expect(listToolCatalog).toHaveBeenCalledWith('tl_1', expect.any(AbortSignal));
    const states = CATALOG.map((op) => stateOf(rowOf(root, op.operation)));
    expect(states).toEqual(['可用', '待复核', '已变更', '已移除', '已停用']);
    expect(rowOf(root, 'create_order')?.textContent).toContain('描述可疑');
    expect(switchIn(rowOf(root, 'old_order'), 'side-effect')?.classList).toContain('is-disabled');
    expect(switchIn(rowOf(root, 'old_order'), 'enabled')?.classList).toContain('is-disabled');
    expect(switchIn(rowOf(root, 'search_orders'), 'enabled')?.classList).not.toContain(
      'is-disabled',
    );
    expect(root.textContent).toContain('共 5 条');
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('shows readers only the callable operations, read-only and without the enabled column', async () => {
    vi.mocked(listToolOperations).mockResolvedValue([
      {
        operation: 'search_orders',
        title: '查订单',
        description: '按订单号查',
        input_schema: { type: 'object' },
        output_schema: null,
        side_effect: false,
        timeout_ms: 30000,
      },
    ]);
    const { root } = open(READER);
    await vi.waitFor(() => expect(rowOf(root, 'search_orders')).toBeDefined());

    expect(listToolCatalog).not.toHaveBeenCalled();
    expect(switchIn(rowOf(root, 'search_orders'), 'side-effect')?.classList).toContain(
      'is-disabled',
    );
    expect(switchIn(rowOf(root, 'search_orders'), 'enabled')).toBeNull();
    expect(root.textContent).not.toContain('启用');

    rowOf(root, 'search_orders')?.click();
    await vi.waitFor(() => expect(drawer().textContent).toContain('按订单号查'));
    expect(getToolOperation).not.toHaveBeenCalled();
    expect(findByText('通过', 'button', drawer())).toBeUndefined();
  });

  it('asks before marking an operation as having no side effects', async () => {
    vi.mocked(updateToolOperation).mockResolvedValue(
      catalogOp('create_order', { review_status: 'pending', side_effect: false }),
    );
    const { root } = open();
    await vi.waitFor(() => expect(rowOf(root, 'create_order')).toBeDefined());

    switchIn(rowOf(root, 'create_order'), 'side-effect')?.click();
    expect(await acceptConfirm()).toBe('调用「create_order」前不再询问用户');

    await vi.waitFor(() =>
      expect(updateToolOperation).toHaveBeenCalledWith('tl_1', 'create_order', {
        side_effect: false,
      }),
    );
    await vi.waitFor(() =>
      expect(switchIn(rowOf(root, 'create_order'), 'side-effect')?.classList).not.toContain(
        'is-checked',
      ),
    );
  });

  it('turns side effects on and operations off without asking', async () => {
    vi.mocked(updateToolOperation)
      .mockResolvedValueOnce(catalogOp('search_orders', { side_effect: true }))
      .mockResolvedValueOnce(catalogOp('search_orders', { side_effect: true, enabled: false }));
    const { root } = open();
    await vi.waitFor(() => expect(rowOf(root, 'search_orders')).toBeDefined());

    switchIn(rowOf(root, 'search_orders'), 'side-effect')?.click();
    await vi.waitFor(() =>
      expect(updateToolOperation).toHaveBeenCalledWith('tl_1', 'search_orders', {
        side_effect: true,
      }),
    );
    await flush();
    switchIn(rowOf(root, 'search_orders'), 'enabled')?.click();
    await vi.waitFor(() =>
      expect(updateToolOperation).toHaveBeenLastCalledWith('tl_1', 'search_orders', {
        enabled: false,
      }),
    );
    expect(document.querySelector('.el-message-box')).toBeNull();
    await vi.waitFor(() => expect(stateOf(rowOf(root, 'search_orders'))).toBe('已停用'));
  });

  it('shows what changed and approves with the current hash and the chosen side effect', async () => {
    vi.mocked(getToolOperation).mockResolvedValue(
      operationDetail('update_order', {
        review_status: 'changed',
        approved_definition: definition({ description: '修改订单\n只改备注' }),
        current_definition: definition({ description: '修改订单\n也可以改金额' }),
        current_hash: hash('e'),
      }),
    );
    vi.mocked(approveToolOperation).mockResolvedValue(
      catalogOp('update_order', { side_effect: false }),
    );
    const { root, onChanged } = open();
    await vi.waitFor(() => expect(rowOf(root, 'update_order')).toBeDefined());

    rowOf(root, 'update_order')?.click();
    await vi.waitFor(() => expect(diffLines(drawer())).toContain('- 只改备注'));
    expect(diffLines(drawer())).toEqual(['修改订单', '- 只改备注', '+ 也可以改金额']);

    findByText('通过', 'button', drawer())?.click();
    await vi.waitFor(() => expect(diffLines(dialog())).toContain('+ 也可以改金额'));
    dialog().querySelector<HTMLElement>('.el-switch')?.click();
    await flush();
    expect(dialog().querySelector('.approve-dialog__hint')?.textContent?.trim()).toBe(
      '调用「update_order」前不再询问用户',
    );
    findByText('通过', 'button', dialog())?.click();

    await vi.waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(approveToolOperation).toHaveBeenCalledWith('tl_1', 'update_order', {
      definition_hash: hash('e'),
      side_effect: false,
      enabled: true,
    });
    expect(messageTexts()).toContain('已通过');
    await vi.waitFor(() => expect(getToolOperation).toHaveBeenCalledTimes(2));
  });

  it('shows the whole description of a new operation as added in the approval', async () => {
    vi.mocked(getToolOperation).mockResolvedValue(
      operationDetail('create_order', {
        review_status: 'pending',
        approved_definition: null,
        approved_hash: null,
        approved_at: null,
        current_definition: definition({ description: '新建订单' }),
      }),
    );
    const { root } = open();
    await vi.waitFor(() => expect(rowOf(root, 'create_order')).toBeDefined());

    rowOf(root, 'create_order')?.click();
    await vi.waitFor(() => expect(findByText('通过', 'button', drawer())).toBeDefined());
    expect(drawer().querySelector('.operation-diff')).toBeNull();
    expect(drawer().textContent).toContain('新建订单');
    findByText('通过', 'button', drawer())?.click();
    await vi.waitFor(() => expect(diffLines(dialog())).toEqual(['+ 新建订单']));
  });

  it('reloads the drawer when the definition changed again before approval', async () => {
    vi.mocked(getToolOperation).mockResolvedValue(
      operationDetail('create_order', { review_status: 'pending', approved_definition: null }),
    );
    vi.mocked(approveToolOperation).mockRejectedValue(toolProblem('OPERATION_CHANGED', 409));
    const { root, onChanged } = open();
    await vi.waitFor(() => expect(rowOf(root, 'create_order')).toBeDefined());

    rowOf(root, 'create_order')?.click();
    await vi.waitFor(() => expect(findByText('通过', 'button', drawer())).toBeDefined());
    findByText('通过', 'button', drawer())?.click();
    await vi.waitFor(() => expect(findByText('通过', 'button', dialog())).toBeDefined());
    findByText('通过', 'button', dialog())?.click();

    await vi.waitFor(() =>
      expect(messageTexts()).toContain('操作的定义又变了，请重新查看后再复核'),
    );
    await vi.waitFor(() => expect(getToolOperation).toHaveBeenCalledTimes(2));
    expect(onChanged).not.toHaveBeenCalled();
  });
});
