import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { type Component, h } from 'vue';
import { createMemoryHistory, createRouter } from 'vue-router';
import { getToolPackage } from '@/api/packages';
import { getStoreStatus } from '@/api/store';
import type { ToolOut } from '@/api/tools';
import { ROUTE_NAMES } from '@/router/routes';
import { useToolStore } from '@/stores/toolStore';
import { findByText, flush, mount, unmountAll } from '@/testing';
import { messageTexts } from '../../models/shared/fixtures';
import { toolProblem } from '../fixtures';
import OverviewTab from './OverviewTab.vue';
import { PACKAGE_ID, packageTool, storeStatus, toolPackage } from './packageFixtures';
import PackageVersionsTab from './PackageVersionsTab.vue';

vi.mock('@/api/store', async (original) => ({
  ...(await original<typeof import('@/api/store')>()),
  getStoreStatus: vi.fn(),
}));

vi.mock('@/api/packages', async (original) => ({
  ...(await original<typeof import('@/api/packages')>()),
  getToolPackage: vi.fn(),
}));

async function open(component: Component = OverviewTab) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      {
        path: '/tools/store/:namespace/:name',
        name: ROUTE_NAMES.toolStorePackage,
        component: { render: () => null },
      },
      { path: '/:rest(.*)*', component: { render: () => null } },
    ],
  });
  const viewer = { permissions: ['tool.read'] };
  const mounted = mount(component, { tool: packageTool('t1') }, viewer, { router });
  await useToolStore().ensure();
  await flush();
  return mounted;
}

function facts(root: HTMLElement): Record<string, string> {
  return Object.fromEntries(
    [...root.querySelectorAll('.package-overview__facts dt')].map((term) => [
      term.textContent?.trim() ?? '',
      term.nextElementSibling?.textContent?.trim() ?? '',
    ]),
  );
}

describe('OverviewTab', () => {
  beforeEach(() => {
    vi.mocked(getStoreStatus).mockReset().mockResolvedValue(storeStatus());
    vi.mocked(getToolPackage).mockReset().mockResolvedValue(toolPackage());
  });

  afterEach(unmountAll);

  it('describes the installed package and links back to the store', async () => {
    const { root } = await open();
    expect(getToolPackage).toHaveBeenCalledWith('t1', expect.any(AbortSignal));
    expect(facts(root)).toEqual({
      包: PACKAGE_ID,
      发布者: '示例公司',
      许可证: 'Apache-2.0',
      主页: 'https://example.test/orders',
    });
    expect(root.querySelector('.package-overview__link')?.getAttribute('href')).toBe(
      '/tools/store/com.example/orders',
    );
    expect(root.querySelector('.permission-summary')?.textContent).toContain('api.example.test');
  });

  it('does not link to the store without one, nor to a homepage that is not http', async () => {
    vi.mocked(getStoreStatus).mockRejectedValue(toolProblem('STORE_NOT_ENABLED', 404));
    vi.mocked(getToolPackage).mockResolvedValue(
      toolPackage({ homepage: 'data:text/html,x', publisher: null }),
    );
    const { root } = await open();
    expect(root.querySelector('a')).toBeNull();
    expect(facts(root)).toEqual({
      包: PACKAGE_ID,
      发布者: '—',
      许可证: 'Apache-2.0',
    });
  });

  it('reads the package again when the tool changes, and can retry', async () => {
    vi.mocked(getToolPackage)
      .mockRejectedValueOnce(toolProblem('INTERNAL_ERROR', 500))
      .mockResolvedValue(toolPackage({ license: 'MIT' }));
    const { root, props } = await open();
    findByText('重试', 'button', root)?.click();
    await vi.waitFor(() => expect(facts(root)['许可证']).toBe('MIT'));
    props.tool = packageTool('t1', { etag: 'W/"2"' });
    await flush();
    expect(getToolPackage).toHaveBeenCalledTimes(3);
  });

  it('keeps what it shows and tells once when the open tabs cannot read the package again', async () => {
    const tabs = ({ tool }: { tool: ToolOut }) => [
      h(OverviewTab, { tool }),
      h(PackageVersionsTab, { tool }),
    ];
    const { root, props } = await open(tabs);
    expect(root.querySelector('.package-versions')?.textContent).toContain('1.0.0');
    vi.mocked(getToolPackage).mockRejectedValue(toolProblem('INTERNAL_ERROR', 500));
    props.tool = packageTool('t1', { etag: 'W/"2"' });
    await vi.waitFor(() => expect(messageTexts()).toHaveLength(1));
    await flush();
    expect(getToolPackage).toHaveBeenCalledTimes(4);
    expect(messageTexts()).toHaveLength(1);
    expect(facts(root)['许可证']).toBe('Apache-2.0');
    expect(root.querySelector('.package-versions')?.textContent).toContain('1.0.0');
  });
});
