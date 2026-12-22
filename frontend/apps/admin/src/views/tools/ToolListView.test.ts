import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter } from 'vue-router';
import { deleteTool, disableTool, listToolReferences, listTools, syncTool } from '@/api/tools';
import { findByText, flush, mount, probeTableColumns, typeInto, unmountAll } from '@/testing';
import { acceptConfirm, messageTexts, pickOption } from '../models/shared/fixtures';
import { page, reference, toolItem, toolProblem } from './fixtures';
import ToolListView from './ToolListView.vue';

vi.mock('@/api/tools', async (original) => ({
  ...(await original<typeof import('@/api/tools')>()),
  listTools: vi.fn(),
  listToolReferences: vi.fn(),
  syncTool: vi.fn(),
  enableTool: vi.fn(),
  disableTool: vi.fn(),
  deleteTool: vi.fn(),
}));

const READER = { permissions: ['tool.read'] };
const MANAGER = { permissions: ['tool.read', 'tool.manage'] };

function makeRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/tools/list', name: 'ToolList', component: { render: () => null } },
      { path: '/tools/:toolId', name: 'ToolDetail', component: { render: () => null } },
    ],
  });
}

async function open(viewer = MANAGER) {
  const router = makeRouter();
  await router.push('/tools/list');
  const mounted = mount(ToolListView, {}, viewer, { router });
  await flush();
  return { ...mounted, router };
}

function rows(root: HTMLElement): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>('.el-table__body-wrapper .el-table__row')];
}

function rowOf(root: HTMLElement, name: string): HTMLElement | undefined {
  return rows(root).find((row) => row.textContent?.includes(name));
}

function cellTexts(row: HTMLElement | undefined): string[] {
  return [...(row?.querySelectorAll('td') ?? [])].map((cell) => cell.textContent?.trim() ?? '');
}

describe('ToolListView', () => {
  beforeEach(() => {
    vi.mocked(listTools).mockReset().mockResolvedValue(page([]));
    vi.mocked(listToolReferences).mockReset().mockResolvedValue([]);
    vi.mocked(syncTool).mockReset();
    vi.mocked(disableTool).mockReset();
    vi.mocked(deleteTool).mockReset().mockResolvedValue(undefined);
  });

  afterEach(unmountAll);

  it('shows the status, the address origin and a badge for operations waiting for review', async () => {
    vi.mocked(listTools).mockResolvedValue(
      page([
        toolItem('crm', { name: '客户系统', pending_review_count: 3 }),
        toolItem('mail', { name: '邮件', status: 'disabled' }),
        toolItem('wiki', { name: '百科', sync_status: 'failed' }),
        toolItem('old', { name: '旧服务', status: 'revoked' }),
      ]),
    );
    const { root } = await open(READER);

    const crm = rowOf(root, '客户系统');
    expect(cellTexts(crm)).toEqual(
      expect.arrayContaining(['https://crm.example.com:443', '正常', '2', '3']),
    );
    expect(crm?.querySelector('.el-badge__content')?.textContent?.trim()).toBe('3');
    expect(rowOf(root, '邮件')?.querySelector('.el-badge__content')).toBeNull();
    expect(cellTexts(rowOf(root, '邮件'))).toContain('已停用');
    expect(cellTexts(rowOf(root, '百科'))).toContain('连接失败');
    expect(cellTexts(rowOf(root, '旧服务'))).toContain('已吊销');
    expect(root.querySelector('a[href="/tools/crm"]')?.textContent?.trim()).toBe('客户系统');
    expect(root.textContent).toContain('共 4 条');
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('hides the register button and the row actions without tool.manage', async () => {
    vi.mocked(listTools).mockResolvedValue(page([toolItem('crm')]));
    const { root } = await open(READER);

    expect(findByText('注册')).toBeUndefined();
    expect(findByText('同步', 'button', root)).toBeUndefined();
    expect(findByText('停用', 'button', root)).toBeUndefined();
    expect(findByText('删除', 'button', root)).toBeUndefined();
  });

  it('offers to register from the empty state only to managers', async () => {
    const reader = await open(READER);
    expect(reader.root.textContent).toContain('暂无工具');
    expect(findByText('注册', 'button', reader.root)).toBeUndefined();
    unmountAll();

    const { root } = await open(MANAGER);
    expect(root.querySelector('.empty-state')?.textContent).toContain('暂无工具');
    expect(findByText('注册', 'button', root.querySelector('.empty-state') ?? root)).toBeDefined();
  });

  it('filters by name and status with field names as placeholders', async () => {
    const { root } = await open(READER);
    const input = root.querySelector<HTMLInputElement>('input[placeholder="名称"]');
    const select = root.querySelector('.tool-list__status');
    expect(input).not.toBeNull();
    expect(select?.textContent).toContain('状态');

    typeInto(input as HTMLInputElement, ' 客户 ');
    input?.dispatchEvent(new Event('change', { bubbles: true }));
    await flush();
    await pickOption(select, '已停用');

    await vi.waitFor(() =>
      expect(listTools).toHaveBeenLastCalledWith({
        q: '客户',
        status: 'disabled',
        cursor: undefined,
      }),
    );
  });

  it('says how many agents will fail before disabling', async () => {
    vi.mocked(listTools).mockResolvedValue(page([toolItem('crm', { name: '客户系统' })]));
    vi.mocked(listToolReferences).mockResolvedValue([
      reference('a1', { in_use: true, version: 2 }),
      reference('a1', { binding_id: 'bind_2', in_use: true, version: 2 }),
      reference('a2', { in_use: true, version: 1 }),
      reference('a3'),
    ]);
    vi.mocked(disableTool).mockResolvedValue({} as never);
    const { root } = await open();
    vi.mocked(listTools).mockClear();

    findByText('停用', 'button', rowOf(root, '客户系统'))?.click();
    expect(await acceptConfirm()).toBe('停用后，用到它的 2 个智能体运行时会失败');

    await vi.waitFor(() => expect(disableTool).toHaveBeenCalledWith('crm'));
    await vi.waitFor(() => expect(listTools).toHaveBeenCalled());
    expect(messageTexts()).toContain('已停用');
  });

  it('lists the bindings that go away with the tool before deleting it', async () => {
    vi.mocked(listTools).mockResolvedValue(page([toolItem('crm', { name: '客户系统' })]));
    vi.mocked(listToolReferences).mockResolvedValue([reference('a1'), reference('a2')]);
    const { root } = await open();

    findByText('删除', 'button', rowOf(root, '客户系统'))?.click();
    expect(await acceptConfirm()).toBe('删除后不能恢复，它的 2 个绑定会一起删掉');
    await vi.waitFor(() => expect(deleteTool).toHaveBeenCalledWith('crm'));
  });

  it('refuses to delete a tool that a live version still uses', async () => {
    vi.mocked(listTools).mockResolvedValue(page([toolItem('crm', { name: '客户系统' })]));
    vi.mocked(listToolReferences).mockResolvedValue([
      reference('a1', { in_use: true, version: 3 }),
    ]);
    const { root } = await open();

    findByText('删除', 'button', rowOf(root, '客户系统'))?.click();
    await vi.waitFor(() =>
      expect(messageTexts()).toContain('1 个智能体的线上版本还在用它，不能删除'),
    );
    expect(document.querySelector('.el-message-box')).toBeNull();
    expect(deleteTool).not.toHaveBeenCalled();
  });

  it('reports what a manual sync found, and why it could not connect', async () => {
    vi.mocked(listTools).mockResolvedValue(page([toolItem('crm', { name: '客户系统' })]));
    vi.mocked(syncTool).mockResolvedValueOnce({ added: ['a'], changed: [], removed: ['b'] });
    const { root } = await open();

    findByText('同步', 'button', rowOf(root, '客户系统'))?.click();
    await vi.waitFor(() => expect(messageTexts()).toContain('已同步：新增 1，变更 0，移除 1'));

    vi.mocked(syncTool).mockRejectedValueOnce(toolProblem('MCP_CONNECT_FAILED', 502, '连接超时'));
    findByText('同步', 'button', rowOf(root, '客户系统'))?.click();
    await vi.waitFor(() => expect(messageTexts()).toContain('连不上 MCP 服务：连接超时'));
  });
});
