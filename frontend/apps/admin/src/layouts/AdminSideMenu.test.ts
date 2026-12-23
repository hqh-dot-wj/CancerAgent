import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter } from 'vue-router';
import { getStoreStatus } from '@/api/store';
import { flush, mount, unmountAll } from '@/testing';
import { toolProblem } from '@/views/tools/fixtures';
import { storeStatus } from '@/views/tools/package/packageFixtures';
import AdminSideMenu from './AdminSideMenu.vue';

vi.mock('@/api/store', async (original) => ({
  ...(await original<typeof import('@/api/store')>()),
  getStoreStatus: vi.fn(),
}));

async function open(permissions: string[]) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/:rest(.*)*', component: { render: () => null } }],
  });
  await router.push('/');
  const mounted = mount(AdminSideMenu, {}, { permissions }, { router });
  await flush();
  return mounted;
}

/** 「工具中心」分组下的菜单项 */
function toolEntries(root: HTMLElement): string[] {
  const group = [...root.querySelectorAll('.el-sub-menu')].find((item) =>
    item.querySelector('.el-sub-menu__title')?.textContent?.includes('工具中心'),
  );
  return [...(group?.querySelectorAll('.el-menu-item') ?? [])].map(
    (item) => item.textContent?.trim() ?? '',
  );
}

describe('AdminSideMenu', () => {
  beforeEach(() => {
    vi.mocked(getStoreStatus).mockReset().mockResolvedValue(storeStatus());
  });

  afterEach(unmountAll);

  it('shows the store next to the tools once the platform says it is enabled', async () => {
    const { root } = await open(['tool.read']);
    expect(toolEntries(root)).toEqual(['工具', '仓库', '出网白名单']);
    expect(getStoreStatus).toHaveBeenCalledTimes(1);
  });

  it('hides the store when the platform has none', async () => {
    vi.mocked(getStoreStatus).mockRejectedValue(toolProblem('STORE_NOT_ENABLED', 404));
    const { root } = await open(['tool.read']);
    expect(toolEntries(root)).toEqual(['工具', '出网白名单']);
  });

  it('does not ask about the store without tool.read, and asks once it is granted', async () => {
    const { root, session } = await open([]);
    expect(getStoreStatus).not.toHaveBeenCalled();
    expect(toolEntries(root)).toEqual([]);

    if (session.me) {
      session.me = { ...session.me, permissions: ['tool.read'] };
    }
    await flush();
    expect(getStoreStatus).toHaveBeenCalledTimes(1);
    expect(toolEntries(root)).toContain('仓库');
  });
});
