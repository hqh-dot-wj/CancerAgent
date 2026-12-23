import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter } from 'vue-router';
import { getTool } from '@/api/tools';
import { ROUTE_NAMES } from '@/router/routes';
import { findByText, flush, mount, unmountAll } from '@/testing';
import { functionTool } from './function/functionFixtures';
import ToolDetailView from './ToolDetailView.vue';

/** 各页签另有测试：换成只显示名字的桩 */
const { tabStub } = vi.hoisted(() => ({
  tabStub: async (name: string) => {
    const { defineComponent, h } = await import('vue');
    return {
      default: defineComponent({
        name: `Stub-${name}`,
        inheritAttrs: false,
        setup() {
          return () => h('div', { class: 'tab-stub', 'data-tab': name });
        },
      }),
    };
  },
}));

vi.mock('./function/CodeTab.vue', () => tabStub('code'));
vi.mock('./function/VersionsTab.vue', () => tabStub('versions'));
vi.mock('./detail/SettingsTab.vue', () => tabStub('settings'));
vi.mock('./detail/ReferencesTab.vue', () => tabStub('references'));
vi.mock('@/components/grant/ResourceGrantPanel.vue', () => tabStub('grants'));

vi.mock('@/api/tools', async (original) => ({
  ...(await original<typeof import('@/api/tools')>()),
  getTool: vi.fn(),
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

describe('ToolDetailView for function tools', () => {
  beforeEach(() => {
    vi.mocked(getTool)
      .mockReset()
      .mockResolvedValue(functionTool('fn1', { name: '大写' }));
  });

  afterEach(unmountAll);

  it('opens on the code tab, shows the current version and has no sync', async () => {
    const { root, router } = await open('/tools/fn1');
    expect(tabNames(root)).toEqual(['代码', '版本', '设置', '授权', '引用']);
    expect(activeTab(root)).toBe('代码');
    expect(root.querySelector('[data-tab="code"]')).not.toBeNull();
    const readings = root.querySelector('.tool-header')?.textContent ?? '';
    expect(readings).toContain('正常');
    expect(readings).toContain('当前版本v2');
    expect(readings).not.toContain('最近同步');
    expect(findByText('同步')).toBeUndefined();
    expect(findByText('停用')).toBeDefined();
    expect(router.currentRoute.value.query.tab).toBeUndefined();
  });

  it('says it is not published yet', async () => {
    vi.mocked(getTool).mockResolvedValue(functionTool('fn1', { function: null }));
    const { root } = await open('/tools/fn1?tab=versions');
    expect(activeTab(root)).toBe('版本');
    expect(root.querySelector('.tool-header')?.textContent).toContain('未发布');
  });

  it('keeps the code away from readers', async () => {
    vi.mocked(getTool).mockResolvedValue(functionTool('fn1', { my_actions: ['view', 'use'] }));
    const { root, router } = await open('/tools/fn1?tab=code', READER);
    expect(tabNames(root)).toEqual(['版本', '设置', '引用']);
    expect(activeTab(root)).toBe('版本');
    await vi.waitFor(() => expect(router.currentRoute.value.query.tab).toBe('versions'));
    expect(root.querySelector('[data-tab="code"]')).toBeNull();
  });
});
