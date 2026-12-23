import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter } from 'vue-router';
import type { PackageToolOut } from '@/api/packages';
import { getTool, type ToolOut } from '@/api/tools';
import { ROUTE_NAMES } from '@/router/routes';
import { findByText, flush, mount, unmountAll } from '@/testing';
import { SYNCED_AT } from './fixtures';
import { isPackageTab, visibleTabs } from './detail/tabs';
import { packageTool, skillTool } from './package/packageFixtures';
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

vi.mock('./package/OverviewTab.vue', () => tabStub('overview'));
vi.mock('./package/ConfigTab.vue', () => tabStub('config'));
vi.mock('./package/PackageOperationsTab.vue', () => tabStub('package-operations'));
vi.mock('./package/PackageVersionsTab.vue', () => tabStub('package-versions'));
vi.mock('./skill/SkillTab.vue', () => tabStub('skill'));
vi.mock('./detail/SettingsTab.vue', () => tabStub('settings'));
vi.mock('./detail/OperationsTab.vue', () => tabStub('operations'));
vi.mock('./function/VersionsTab.vue', () => tabStub('versions'));
vi.mock('./detail/ReferencesTab.vue', () => tabStub('references'));
vi.mock('@/components/grant/ResourceGrantPanel.vue', () => tabStub('grants'));

vi.mock('@/api/tools', async (original) => ({
  ...(await original<typeof import('@/api/tools')>()),
  getTool: vi.fn(),
}));

const MANAGER = ['tool.read', 'tool.manage'];
const Blank = { render: () => null };

async function open(tool: ToolOut, path = '/tools/t1', permissions = MANAGER) {
  vi.mocked(getTool).mockResolvedValue(tool);
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/tools/:toolId', name: ROUTE_NAMES.toolDetail, component: Blank }],
  });
  await router.push(path);
  const mounted = mount(ToolDetailView, {}, { permissions }, { router });
  await flush();
  await flush();
  return mounted;
}

function tabNames(root: HTMLElement): string[] {
  return [...root.querySelectorAll('.el-tabs__item')].map((tab) => tab.textContent?.trim() ?? '');
}

function shownTabs(root: HTMLElement): string[] {
  return [...root.querySelectorAll<HTMLElement>('.tab-stub')].map((tab) => tab.dataset.tab ?? '');
}

function headerOf(summary: Partial<PackageToolOut>, extra: Partial<ToolOut> = {}) {
  return open(packageTool('t1', extra, summary)).then(({ root }) => ({
    root,
    header: root.querySelector('.tool-header') as HTMLElement,
  }));
}

describe('ToolDetailView for packages from the store', () => {
  beforeEach(() => {
    vi.mocked(getTool).mockReset();
  });

  afterEach(unmountAll);

  it('opens a function package on its overview, without code', async () => {
    const { root } = await open(packageTool('t1'));
    expect(tabNames(root)).toEqual(['概览', '配置', '操作', '版本', '设置', '授权', '引用']);
    expect(shownTabs(root)).toEqual(['overview']);
  });

  it('adds the instructions for skills', async () => {
    const { root } = await open(skillTool('t1'), '/tools/t1?tab=skill');
    expect(tabNames(root)).toEqual([
      '概览',
      '说明',
      '配置',
      '操作',
      '版本',
      '设置',
      '授权',
      '引用',
    ]);
    expect(shownTabs(root)).toEqual(['skill']);
  });

  it.each([
    ['operations', 'package-operations'],
    ['versions', 'package-versions'],
    ['config', 'config'],
    ['settings', 'settings'],
    ['code', 'overview'],
  ])('shows ?tab=%s of a package with the %s panel', async (query, panel) => {
    const { root } = await open(packageTool('t1'), `/tools/t1?tab=${query}`);
    expect(shownTabs(root)).toEqual([panel]);
  });

  it('keeps the tabs of tools made in the console as they were', () => {
    const own = { source: 'manual', my_actions: ['grant'] } as const;
    const mcp = { ...own, my_actions: ['grant' as const], type: 'mcp' as const };
    expect(visibleTabs(mcp, false)).toEqual(['operations', 'settings', 'grants', 'references']);
    expect(isPackageTab(mcp, 'operations')).toBe(false);
  });

  it('reads out the version and what the store has newer', async () => {
    const { root, header } = await headerOf({ latest_version: '1.2.0', withdrawn: true });
    const tags = [...header.querySelectorAll('.el-tag')].map((tag) => tag.textContent?.trim());
    expect(tags).toEqual(['正常', '已撤回', '有新版本 1.2.0']);
    expect(header.textContent).toContain('当前版本1.0.0');
    expect(header.textContent).not.toContain('最近同步');
    expect(findByText('同步', 'button', root)).toBeUndefined();
    expect(findByText('停用', 'button', root)).toBeDefined();
  });

  it('puts why it was revoked right after the state, in red, and offers no enabling', async () => {
    const revocation = { reason: 'malicious' as const, note: '会外传数据', revoked_at: SYNCED_AT };
    const { root, header } = await headerOf({ revocation }, { status: 'revoked' });
    const state = header.querySelector('.tool-header__state');
    expect(state?.querySelector('.el-tag--danger')?.textContent).toBe('已吊销');
    expect(state?.querySelector('.revocation-note__text')?.textContent).toBe('恶意：会外传数据');
    expect(findByText('启用', 'button', root)).toBeUndefined();
    expect(findByText('停用', 'button', root)).toBeUndefined();
    expect(tabNames(root)).toContain('版本');
  });
});
