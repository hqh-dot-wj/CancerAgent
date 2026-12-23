import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter } from 'vue-router';
import { createFunctionTool } from '@/api/toolFunctions';
import { listTools } from '@/api/tools';
import { findByText, flush, mount, probeTableColumns, typeInto, unmountAll } from '@/testing';
import { dialog, inputNamed, messageTexts } from '../models/shared/fixtures';
import { page, toolItem, toolProblem } from './fixtures';
import { functionTool } from './function/functionFixtures';
import ToolListView from './ToolListView.vue';

vi.mock('@/api/tools', async (original) => ({
  ...(await original<typeof import('@/api/tools')>()),
  listTools: vi.fn(),
}));

vi.mock('@/api/toolFunctions', async (original) => ({
  ...(await original<typeof import('@/api/toolFunctions')>()),
  createFunctionTool: vi.fn(),
}));

const READER = { permissions: ['tool.read'] };
const MANAGER = { permissions: ['tool.read', 'tool.manage'] };

async function open(viewer = MANAGER) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/tools/list', name: 'ToolList', component: { render: () => null } },
      { path: '/tools/:toolId', name: 'ToolDetail', component: { render: () => null } },
    ],
  });
  await router.push('/tools/list');
  const mounted = mount(ToolListView, {}, viewer, { router });
  await flush();
  return { ...mounted, router };
}

function cellsOf(root: HTMLElement, name: string): string[] {
  const row = [
    ...root.querySelectorAll<HTMLElement>('.el-table__body-wrapper .el-table__row'),
  ].find((item) => item.textContent?.includes(name));
  return [...(row?.querySelectorAll('td') ?? [])].map((cell) => cell.textContent?.trim() ?? '');
}

function createButton(): HTMLButtonElement {
  return findByText('新建', 'button', dialog()) as HTMLButtonElement;
}

describe('ToolListView with function tools', () => {
  beforeEach(() => {
    vi.mocked(listTools)
      .mockReset()
      .mockResolvedValue(
        page([
          toolItem('crm', { name: '客户系统' }),
          toolItem('fn1', {
            name: '大写',
            type: 'function',
            server_origin: null,
            last_synced_at: null,
          }),
        ]),
      );
    vi.mocked(createFunctionTool).mockReset();
  });

  afterEach(unmountAll);

  it('shows the type and leaves the address of function tools empty', async () => {
    const { root } = await open();
    const headers = [...root.querySelectorAll('.el-table__header th')].map((cell) =>
      cell.textContent?.trim(),
    );
    expect(headers.slice(0, 3)).toEqual(['名称', '类型', '地址']);
    expect(cellsOf(root, '客户系统').slice(1, 3)).toEqual(['MCP', 'https://crm.example.com:443']);
    expect(cellsOf(root, '大写').slice(1, 3)).toEqual(['函数', '']);
    expect(cellsOf(root, '客户系统').at(-1)).toBe('同步停用删除');
    expect(cellsOf(root, '大写').at(-1)).toBe('停用删除');
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('creates a function tool and opens its code tab', async () => {
    vi.mocked(createFunctionTool).mockResolvedValue(functionTool('fn9', { function: null }));
    const { root, router } = await open();
    findByText('新建函数工具', 'button', root)?.click();
    await flush();
    expect(dialog().querySelector('.el-dialog__title')?.textContent).toBe('新建函数工具');
    expect(createButton().disabled).toBe(true);

    typeInto(inputNamed('name', dialog()), '  大写  ');
    typeInto(inputNamed('description', dialog()), '把文本转成大写');
    await flush();
    createButton().click();

    await vi.waitFor(() => expect(router.currentRoute.value.params.toolId).toBe('fn9'));
    expect(router.currentRoute.value.query).toEqual({ tab: 'code' });
    expect(createFunctionTool).toHaveBeenCalledWith(
      { name: '大写', description: '把文本转成大写' },
      expect.any(String),
    );
    expect(messageTexts()).toContain('已新建');
  });

  it('puts a duplicate name under the name and keeps the same idempotency key', async () => {
    vi.mocked(createFunctionTool)
      .mockRejectedValueOnce(toolProblem('TOOL_NAME_DUPLICATE', 409))
      .mockRejectedValueOnce(toolProblem('TOOLHUB_UNINITIALIZED', 503));
    const { root } = await open();
    findByText('新建函数工具', 'button', root)?.click();
    await flush();
    typeInto(inputNamed('name', dialog()), '大写');
    await flush();

    createButton().click();
    await vi.waitFor(() => expect(dialog().textContent).toContain('已有同名的工具'));
    createButton().click();
    await vi.waitFor(() => expect(dialog().textContent).toContain('工具中心尚未完成初始化'));
    const [first, second] = vi.mocked(createFunctionTool).mock.calls;
    expect(first?.[0]).toEqual({ name: '大写' });
    expect(second?.[1]).toBe(first?.[1]);
  });

  it('hides the button without tool.manage', async () => {
    const { root } = await open(READER);
    expect(findByText('新建函数工具', 'button', root)).toBeUndefined();
  });
});
