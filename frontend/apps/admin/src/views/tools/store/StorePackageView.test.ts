import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter } from 'vue-router';
import { installPackage } from '@/api/packages';
import { getStorePackage, getStoreReadme, getStoreVersion } from '@/api/store';
import { ROUTE_NAMES } from '@/router/routes';
import { findByText, flush, mount, probeTableColumns, unmountAll } from '@/testing';
import { dialog, messageTexts } from '../../models/shared/fixtures';
import { toolProblem } from '../fixtures';
import {
  PACKAGE_ID,
  packageProblem,
  packageTool,
  permissions,
  storePackage,
  storeVersion,
  storeVersionItem,
} from '../package/packageFixtures';
import StorePackageView from './StorePackageView.vue';

vi.mock('@/api/store', async (original) => ({
  ...(await original<typeof import('@/api/store')>()),
  getStorePackage: vi.fn(),
  getStoreVersion: vi.fn(),
  getStoreReadme: vi.fn(),
}));

vi.mock('@/api/packages', async (original) => ({
  ...(await original<typeof import('@/api/packages')>()),
  installPackage: vi.fn(),
}));

const READER = ['tool.read'];
const INSTALLER = ['tool.read', 'tool.install'];
const Blank = { render: () => null };

async function open(permissionCodes = INSTALLER) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      {
        path: '/tools/store/:namespace/:name',
        name: ROUTE_NAMES.toolStorePackage,
        component: Blank,
      },
      { path: '/tools/:toolId', name: ROUTE_NAMES.toolDetail, component: Blank },
    ],
  });
  await router.push('/tools/store/com.example/orders');
  const mounted = mount(StorePackageView, {}, { permissions: permissionCodes }, { router });
  await flush();
  await flush();
  await flush();
  return { ...mounted, router };
}

function side(root: HTMLElement): string {
  return root.querySelector('.store-package__side')?.textContent ?? '';
}

async function openVersions(root: HTMLElement): Promise<HTMLElement[]> {
  findByText('版本', '.el-tabs__item', root)?.click();
  await flush();
  return [...root.querySelectorAll<HTMLElement>('.store-versions__row')];
}

describe('StorePackageView', () => {
  beforeEach(() => {
    vi.mocked(getStorePackage).mockReset().mockResolvedValue(storePackage());
    vi.mocked(getStoreVersion)
      .mockReset()
      .mockImplementation((_id, version) =>
        Promise.resolve(
          storeVersion(version, {
            permissions: permissions({ network: [`v${version}.example.test`] }),
          }),
        ),
      );
    vi.mocked(getStoreReadme).mockReset().mockResolvedValue({
      text: '# 用法\n\n[文档](https://docs.example.test) ![图](https://img.example.test/a.png) <b>x</b>',
    });
    vi.mocked(installPackage).mockReset();
  });

  afterEach(unmountAll);

  it('heads the page with who publishes it, its type and risk', async () => {
    const { root } = await open();
    expect(getStorePackage).toHaveBeenCalledWith(PACKAGE_ID, expect.any(AbortSignal));
    expect(root.querySelector('h1')?.textContent).toBe('订单工具');
    const facts = root.querySelector('.store-package__facts')?.textContent ?? '';
    for (const part of [PACKAGE_ID, '示例公司', '函数', 'L1']) {
      expect(facts).toContain(part);
    }
    const website = findByText('仓库网页', 'a', root) as HTMLAnchorElement;
    expect([website.target, website.rel]).toEqual(['_blank', 'noopener noreferrer']);
  });

  it('renders the readme as untrusted Markdown: no images, no HTML, links in a new window', async () => {
    const { root } = await open();
    const readme = root.querySelector('.package-readme__content');
    expect(readme?.querySelector('h1')?.textContent).toBe('用法');
    expect(readme?.querySelector('img, b')).toBeNull();
    expect(readme?.innerHTML).not.toContain('img.example.test');
    const link = readme?.querySelector('a');
    expect([link?.target, link?.rel]).toEqual(['_blank', 'noopener noreferrer']);
  });

  it('drops a store address that is not http', async () => {
    vi.mocked(getStorePackage).mockResolvedValue(storePackage({ web_url: 'javascript:alert(1)' }));
    const { root } = await open();
    expect(root.querySelector('.store-package__facts a')).toBeNull();
  });

  it('switches the permissions and the readme with the selected version', async () => {
    vi.mocked(getStorePackage).mockResolvedValue(
      storePackage({
        versions: [
          storeVersionItem('1.1.0'),
          storeVersionItem('1.0.0', { status: 'withdrawn', risk: 'L0' }),
        ],
      }),
    );
    const { root } = await open();
    expect(side(root)).toContain('v1.1.0.example.test');
    const rows = await openVersions(root);
    const cells = rows.map((row) =>
      [...row.querySelectorAll('td')].map((cell) => cell.textContent?.trim()),
    );
    expect(cells.map((row) => row.slice(0, 3))).toEqual([
      ['1.1.0', 'L1', '已发布'],
      ['1.0.0', 'L0', '已撤回'],
    ]);
    expect(probeTableColumns().failures).toEqual([]);
    rows[1]?.querySelector('td')?.click();
    await vi.waitFor(() => expect(side(root)).toContain('v1.0.0.example.test'));
    expect(getStoreReadme).toHaveBeenLastCalledWith(PACKAGE_ID, '1.0.0', expect.any(AbortSignal));
  });

  it('does not ask for a readme the version does not have', async () => {
    vi.mocked(getStoreVersion).mockResolvedValue(storeVersion('1.1.0', { has_readme: false }));
    const { root } = await open();
    expect(root.querySelector('.package-readme')?.textContent).toContain('暂无说明');
    expect(getStoreReadme).not.toHaveBeenCalled();
  });

  it('installs and moves on to the tool', async () => {
    vi.mocked(installPackage).mockResolvedValue(packageTool('t9'));
    const { root, router } = await open();
    findByText('安装', 'button', root)?.click();
    await flush();
    await flush();
    findByText('安装', 'button', dialog())?.click();
    await vi.waitFor(() => expect(router.currentRoute.value.params.toolId).toBe('t9'));
    expect(router.currentRoute.value.name).toBe('ToolDetail');
  });

  it('keeps the dialog and its reason when someone else installed the package first', async () => {
    vi.mocked(installPackage).mockRejectedValue(
      packageProblem('PACKAGE_ALREADY_INSTALLED', [], '已安装 1.0.0'),
    );
    const { root } = await open();
    findByText('安装', 'button', root)?.click();
    await flush();
    await flush();
    // 装的是低一点的版本：选中的版本还能升上去，没有装不了的原因
    vi.mocked(getStorePackage).mockResolvedValue(
      storePackage({ installed: { tool_id: 't3', version: '1.0.0' } }),
    );
    const read = vi.mocked(getStoreVersion).mock.calls.length;
    const install = findByText('安装', 'button', dialog()) as HTMLButtonElement;
    install.click();
    await vi.waitFor(() => expect(findByText('查看已安装', 'button', root)).toBeDefined());
    await flush();
    // 对话框和侧栏各取一次
    expect(getStoreVersion).toHaveBeenCalledTimes(read + 2);
    expect(dialog().textContent).toContain('这个包已经安装过了：已安装 1.0.0');
    expect(install.disabled).toBe(true);

    findByText('取消', 'button', dialog())?.click();
    await flush();
    expect(document.querySelector('.el-dialog')).toBeNull();
  });

  it('keeps the page and tells when it cannot be read again after a failure', async () => {
    vi.mocked(installPackage).mockRejectedValue(toolProblem('EXECUTOR_UNAVAILABLE', 503));
    const { root } = await open();
    findByText('安装', 'button', root)?.click();
    await flush();
    await flush();
    vi.mocked(getStorePackage).mockRejectedValue(toolProblem('STORE_SYNC_UNAVAILABLE', 503));
    findByText('安装', 'button', dialog())?.click();
    await vi.waitFor(() => expect(messageTexts()).toEqual(['没能发起同步，请稍后再试']));
    expect(root.querySelector('h1')?.textContent).toBe('订单工具');
    expect(dialog().textContent).toContain('执行服务暂时不可用');
  });

  it('leaves the dialog behind when moving to another package', async () => {
    const { root, router } = await open();
    findByText('安装', 'button', root)?.click();
    await flush();
    expect(dialog().textContent).toContain('安装「订单工具」');
    const name = '退款工具';
    vi.mocked(getStorePackage).mockResolvedValue(
      storePackage({ id: 'com.example/refunds', display_name: name }),
    );
    await router.push('/tools/store/com.example/refunds');
    await vi.waitFor(() => expect(root.querySelector('h1')?.textContent).toBe(name));
    await flush();
    expect(document.querySelector('.el-dialog')).toBeNull();
  });

  it('shows why the selected version cannot be installed to people who install', async () => {
    const blocks = [{ code: 'PACKAGE_TOO_NEW' as const, message: '发布满 24 小时才能安装' }];
    vi.mocked(getStoreVersion).mockResolvedValue(storeVersion('1.1.0', { blocks }));
    expect(side((await open()).root)).toContain('发布满 24 小时才能安装');
    unmountAll();
    const reader = await open(READER);
    expect(side(reader.root)).not.toContain('发布满 24 小时才能安装');
    expect(findByText('安装', 'button', reader.root)).toBeUndefined();
  });

  it('links to the tool once installed', async () => {
    vi.mocked(getStorePackage).mockResolvedValue(
      storePackage({ installed: { tool_id: 't3', version: '1.0.0' } }),
    );
    const { root, router } = await open(READER);
    expect(findByText('安装', 'button', root)).toBeUndefined();
    findByText('查看已安装', 'button', root)?.click();
    await vi.waitFor(() => expect(router.currentRoute.value.params.toolId).toBe('t3'));
  });

  it('marks the version that is installed and the one that is shown', async () => {
    vi.mocked(getStorePackage).mockResolvedValue(
      storePackage({ installed: { tool_id: 't3', version: '1.0.0' } }),
    );
    const { root } = await open(READER);
    const [latest, installed] = await openVersions(root);
    expect(latest?.classList.contains('is-selected')).toBe(true);
    expect(latest?.textContent).not.toContain('已安装');
    expect(installed?.classList.contains('is-selected')).toBe(false);
    expect(installed?.textContent).toContain('已安装');
  });

  it('has nothing to install when every version was withdrawn or revoked', async () => {
    vi.mocked(getStorePackage).mockResolvedValue(
      storePackage({
        latest_version: null,
        risk: null,
        versions: [storeVersionItem('1.0.0', { status: 'revoked' })],
      }),
    );
    const { root } = await open();
    expect(findByText('安装', 'button', root)).toBeUndefined();
    expect(side(root)).toContain('v1.0.0.example.test');
  });

  it.each([
    ['STORE_NOT_ENABLED', 404, '没有启用仓库', false],
    ['STORE_PACKAGE_NOT_FOUND', 404, '仓库里没有这个包', false],
    ['INTERNAL_ERROR', 500, '加载失败', true],
  ])('explains %s in one line', async (code, status, text, retry) => {
    vi.mocked(getStorePackage).mockRejectedValue(toolProblem(code, status));
    const { root } = await open();
    expect(root.querySelector('.empty-state__text')?.textContent).toBe(text);
    expect(findByText('重试', 'button', root) !== undefined).toBe(retry);
    expect(getStoreVersion).not.toHaveBeenCalled();
  });
});
