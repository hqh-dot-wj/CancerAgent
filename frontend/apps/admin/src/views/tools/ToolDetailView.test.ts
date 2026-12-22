import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter } from 'vue-router';
import { disableTool, enableTool, getTool, listToolReferences, syncTool } from '@/api/tools';
import { ROUTE_NAMES } from '@/router/routes';
import { findByText, flush, mount, probeTableColumns, unmountAll } from '@/testing';
import { acceptConfirm, messageTexts } from '../models/shared/fixtures';
import { reference, tool, toolProblem } from './fixtures';
import ToolDetailView from './ToolDetailView.vue';

/** 操作、设置页签另有测试；授权页签是共用组件：换成只显示名字的桩 */
const { tabStub } = vi.hoisted(() => ({
  tabStub: async (name: string) => {
    const { defineComponent, h } = await import('vue');
    return {
      default: defineComponent({
        name: `Stub-${name}`,
        inheritAttrs: false,
        setup(_props, { attrs }) {
          return () =>
            h('div', { class: 'tab-stub', 'data-tab': name, 'data-readonly': attrs.readonly });
        },
      }),
    };
  },
}));

vi.mock('./detail/OperationsTab.vue', () => tabStub('operations'));
vi.mock('./detail/SettingsTab.vue', () => tabStub('settings'));
vi.mock('@/components/grant/ResourceGrantPanel.vue', () => tabStub('grants'));

vi.mock('@/api/tools', async (original) => ({
  ...(await original<typeof import('@/api/tools')>()),
  getTool: vi.fn(),
  listToolReferences: vi.fn(),
  syncTool: vi.fn(),
  enableTool: vi.fn(),
  disableTool: vi.fn(),
}));

const Blank = { render: () => null };
const READER = ['tool.read'];
const MANAGER = ['tool.read', 'tool.manage'];

async function open(path: string, permissions = MANAGER) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/tools/list', name: ROUTE_NAMES.toolList, component: Blank },
      { path: '/tools/:toolId', name: ROUTE_NAMES.toolDetail, component: Blank },
      { path: '/agents/:agentId', name: ROUTE_NAMES.agentDetail, component: Blank },
    ],
  });
  await router.push(path);
  const mounted = mount(ToolDetailView, {}, { permissions }, { router });
  await flush();
  await flush();
  return { ...mounted, router };
}

function tabNames(root: HTMLElement): string[] {
  return [...root.querySelectorAll('.el-tabs__item')].map((tab) => tab.textContent?.trim() ?? '');
}

function activeTab(root: HTMLElement): string {
  return root.querySelector('.el-tabs__item.is-active')?.textContent?.trim() ?? '';
}

describe('ToolDetailView', () => {
  beforeEach(() => {
    vi.mocked(getTool)
      .mockReset()
      .mockResolvedValue(tool('tl_1', { name: '客户系统' }));
    vi.mocked(listToolReferences).mockReset().mockResolvedValue([]);
    vi.mocked(syncTool).mockReset();
    vi.mocked(enableTool).mockReset();
    vi.mocked(disableTool).mockReset();
  });

  afterEach(unmountAll);

  it('puts the tool name in the header with its readings and actions', async () => {
    const { root } = await open('/tools/tl_1');

    expect(getTool).toHaveBeenCalledWith('tl_1', expect.any(AbortSignal));
    expect(root.querySelector('h1')?.textContent).toBe('客户系统');
    const readings = root.querySelector('.tool-header')?.textContent ?? '';
    expect(readings).toContain('正常');
    expect(readings).toContain('操作2');
    expect(readings).toContain('待复核 1');
    expect(readings).toContain('最近同步');
    expect(findByText('同步')).toBeDefined();
    expect(findByText('停用')).toBeDefined();
    expect(tabNames(root)).toEqual(['操作', '设置', '授权', '引用']);
  });

  it('shows no write buttons or access tab to readers without grant', async () => {
    vi.mocked(getTool).mockResolvedValue(tool('tl_1', { my_actions: ['view', 'use'] }));
    const { root } = await open('/tools/tl_1', READER);

    expect(findByText('同步')).toBeUndefined();
    expect(findByText('停用')).toBeUndefined();
    expect(tabNames(root)).toEqual(['操作', '设置', '引用']);
  });

  it('lets a reader holding grant manage access', async () => {
    const { root } = await open('/tools/tl_1?tab=grants', READER);
    expect(tabNames(root)).toEqual(['操作', '设置', '授权', '引用']);
    expect(activeTab(root)).toBe('授权');
  });

  it('offers neither sync nor enable on a revoked tool, and keeps access read-only', async () => {
    vi.mocked(getTool).mockResolvedValue(tool('tl_1', { status: 'revoked' }));
    const { root } = await open('/tools/tl_1?tab=grants');

    expect(findByText('同步')).toBeUndefined();
    expect(findByText('启用')).toBeUndefined();
    expect(root.querySelector('.tool-header')?.textContent).toContain('已吊销');
    expect(root.querySelector('[data-tab="grants"]')?.getAttribute('data-readonly')).toBe('true');
  });

  it('confirms with the number of agents that will fail, then reloads', async () => {
    vi.mocked(listToolReferences).mockResolvedValue([
      reference('a1', { in_use: true, version: 4 }),
    ]);
    vi.mocked(disableTool).mockResolvedValue({} as never);
    await open('/tools/tl_1');
    vi.mocked(getTool).mockResolvedValue(tool('tl_1', { status: 'disabled' }));

    findByText('停用')?.click();
    expect(await acceptConfirm()).toBe('停用后，用到它的 1 个智能体运行时会失败');

    await vi.waitFor(() => expect(findByText('启用')).toBeDefined());
    expect(disableTool).toHaveBeenCalledWith('tl_1');
    expect(getTool).toHaveBeenCalledTimes(2);
  });

  it('enables a disabled tool without asking', async () => {
    vi.mocked(getTool).mockResolvedValue(tool('tl_1', { status: 'disabled' }));
    vi.mocked(enableTool).mockResolvedValue(tool('tl_1'));
    await open('/tools/tl_1');

    findByText('启用')?.click();
    await vi.waitFor(() => expect(enableTool).toHaveBeenCalledWith('tl_1'));
    expect(document.querySelector('.el-message-box')).toBeNull();
    await vi.waitFor(() => expect(messageTexts()).toContain('已启用'));
  });

  it('reloads after a failed sync so the failed state shows', async () => {
    vi.mocked(syncTool).mockRejectedValue(toolProblem('MCP_CONNECT_FAILED', 502, '对方返回 500'));
    await open('/tools/tl_1');

    findByText('同步')?.click();
    await vi.waitFor(() => expect(messageTexts()).toContain('连不上 MCP 服务：对方返回 500'));
    expect(getTool).toHaveBeenCalledTimes(2);
  });

  it('lists the agents that use the tool on the references tab', async () => {
    vi.mocked(listToolReferences).mockResolvedValue([
      reference('ag_1', { agent_name: '客服助手', alias: 'crm', in_use: true, version: 3 }),
      reference('ag_2', { agent_name: null, alias: 'crm_backup' }),
    ]);
    const { root } = await open('/tools/tl_1?tab=references');

    await vi.waitFor(() => expect(root.textContent).toContain('客服助手'));
    expect(root.querySelector('a[href="/agents/ag_1"]')?.textContent?.trim()).toBe('客服助手');
    expect(root.querySelector('a[href="/agents/ag_2"]')?.textContent?.trim()).toBe('ag_2');
    expect(root.textContent).toContain('v3 在用');
    expect(root.textContent).toContain('未用');
    expect(root.textContent).toContain('共 2 条');
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('says so when the tool does not exist', async () => {
    vi.mocked(getTool).mockRejectedValue(toolProblem('TOOL_NOT_FOUND', 404));
    const { root } = await open('/tools/tl_x');

    expect(root.textContent).toContain('工具不存在或无权访问');
    expect(root.querySelector('.el-tabs')).toBeNull();
  });
});
