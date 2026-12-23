import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { activatePackageVersion, getToolPackage, upgradePackage } from '@/api/packages';
import { getStoreStatus, getStoreVersion } from '@/api/store';
import { useToolStore } from '@/stores/toolStore';
import { resetUserNames } from '@/composables/useUserNames';
import { findByText, flush, mount, probeTableColumns, unmountAll } from '@/testing';
import { dialog, messageTexts, optionTexts, pickOption } from '../../models/shared/fixtures';
import { hash, SYNCED_AT, toolProblem } from '../fixtures';
import {
  dialogButton,
  EXPANDED_DIFF,
  expectLocked,
  installedVersion,
  PACKAGE_ID,
  packageProblem,
  packageTool,
  permissionChange,
  permissionDiff,
  storeStatus,
  storeVersion,
  storeVersionItem,
  toolPackage,
} from './packageFixtures';
import PackageVersionsTab from './PackageVersionsTab.vue';

vi.mock('@/api/store', async (original) => ({
  ...(await original<typeof import('@/api/store')>()),
  getStoreStatus: vi.fn(),
  getStoreVersion: vi.fn(),
}));

vi.mock('@/api/packages', async (original) => ({
  ...(await original<typeof import('@/api/packages')>()),
  getToolPackage: vi.fn(),
  upgradePackage: vi.fn(),
  activatePackageVersion: vi.fn(),
}));

vi.mock('@/api/directory', async (original) => ({
  ...(await original<typeof import('@/api/directory')>()),
  resolveUserNames: async (ids: string[]) =>
    ids.map((id) => ({ id, display_name: `用户 ${id}`, username: id, status: 'active' })),
}));

const READER = ['tool.read'];
const INSTALLER = ['tool.read', 'tool.install'];
const REVOCATION = { reason: 'vulnerability' as const, note: '有注入漏洞', revoked_at: SYNCED_AT };

/** 装着 1.1.0，保留 1.0.0 和被吊销的 0.9.0 */
const VERSIONS = [
  installedVersion('1.1.0', { status: 'current', changes: null, permissions_sha256: hash('1') }),
  installedVersion('1.0.0', {
    permissions_sha256: hash('2'),
    changes: permissionDiff([permissionChange('timeout', { before: 60, after: 30 })], '1.1.0'),
  }),
  installedVersion('0.9.0', { status: 'revoked', revocation: REVOCATION }),
];

async function open(permissions = INSTALLER, tool = packageTool('t1')) {
  const onChanged = vi.fn();
  const mounted = mount(PackageVersionsTab, { tool, onChanged }, { permissions });
  // 和详情页一样，收到 changed 就重新拉工具
  onChanged.mockImplementation(() => {
    mounted.props.tool = { ...tool };
  });
  await useToolStore().ensure();
  await flush();
  await flush();
  return { ...mounted, onChanged };
}

function rowOf(root: HTMLElement, version: string): HTMLElement | undefined {
  return [...root.querySelectorAll<HTMLElement>('.el-table__body tr')].find(
    (row) => row.querySelector('td')?.textContent?.trim() === version,
  );
}

function textOf(element: Element | null | undefined): string {
  return element?.textContent?.replace(/\s+/g, ' ').trim() ?? '';
}

function tagsOf(element: Element | null | undefined): string[] {
  return [...(element?.querySelectorAll('.el-tag') ?? [])].map(textOf);
}

describe('PackageVersionsTab', () => {
  beforeEach(() => {
    resetUserNames();
    vi.mocked(getStoreStatus).mockReset().mockResolvedValue(storeStatus());
    vi.mocked(getToolPackage)
      .mockReset()
      .mockResolvedValue(toolPackage({ version: '1.1.0', versions: VERSIONS }));
    vi.mocked(getStoreVersion).mockReset();
    vi.mocked(upgradePackage).mockReset();
    vi.mocked(activatePackageVersion).mockReset();
  });

  afterEach(unmountAll);

  it('lists the kept versions with their state, and why one was revoked', async () => {
    const { root } = await open();
    await vi.waitFor(() => expect(textOf(rowOf(root, '1.1.0'))).toContain('用户 u-a'));
    expect(tagsOf(rowOf(root, '1.1.0'))).toEqual(['L1', '当前']);
    expect(tagsOf(rowOf(root, '1.0.0'))).toEqual(['L1', '保留']);
    const revoked = rowOf(root, '0.9.0');
    expect(tagsOf(revoked)).toEqual(['L1', '已吊销']);
    expect(textOf(revoked?.querySelector('.revocation-note__text'))).toBe('有漏洞：有注入漏洞');
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('offers switching only to other versions that are not revoked', async () => {
    const { root } = await open();
    const buttons = ['1.1.0', '1.0.0', '0.9.0'].map((version) =>
      Boolean(findByText('切换', 'button', rowOf(root, version))),
    );
    expect(buttons).toEqual([false, true, false]);
  });

  it('keeps marking the version in use as current after it is revoked', async () => {
    vi.mocked(getToolPackage).mockResolvedValue(
      toolPackage({
        version: '1.1.0',
        versions: [
          installedVersion('1.1.0', { status: 'revoked', changes: null, revocation: REVOCATION }),
          installedVersion('1.0.0'),
        ],
      }),
    );
    const { root } = await open(INSTALLER, packageTool('t1', { status: 'revoked' }));
    expect(tagsOf(rowOf(root, '1.1.0'))).toEqual(['L1', '当前', '已吊销']);
    findByText('切换', 'button', rowOf(root, '1.0.0'))?.click();
    await flush();
    expect(dialog().textContent).toContain('所有绑定马上改用 1.0.0，工具是停用状态，启用后才能用');
  });

  it('shows nothing to do without tool.install', async () => {
    vi.mocked(getToolPackage).mockResolvedValue(
      toolPackage({
        version: '1.1.0',
        versions: VERSIONS,
        upgrades: [storeVersionItem('1.2.0')],
      }),
    );
    const { root } = await open(READER);
    expect([...root.querySelectorAll('button')].map(textOf)).toEqual([]);
  });

  it('switches back after showing what changes', async () => {
    vi.mocked(activatePackageVersion).mockResolvedValue(packageTool('t1'));
    const { root, onChanged } = await open();
    findByText('切换', 'button', rowOf(root, '1.0.0'))?.click();
    await flush();
    expect(dialog().querySelector('.el-dialog__title')?.textContent).toBe('切换到 1.0.0');
    expect(textOf(dialog().querySelector('.permission-changes'))).toBe('执行时限60 秒→30 秒');
    expect(dialog().textContent).toContain('所有绑定马上改用 1.0.0');
    dialogButton('切换').click();
    await vi.waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(activatePackageVersion).toHaveBeenCalledWith('t1', {
      version: '1.0.0',
      permissions_sha256: hash('2'),
    });
    expect(messageTexts()).toContain('已切换到 1.0.0');
  });

  it.each([
    ['PACKAGE_VERSION_REVOKED', 409, '这个版本已被吊销，不能切换过去', true],
    ['PACKAGE_ARCHIVE_UNAVAILABLE', 503, '读不到已安装的包', true],
    ['PACKAGE_VERSION_NOT_FOUND', 404, '没有保留这个版本', false],
  ])('keeps the reason and stops switching after %s', async (code, status, reason, kept) => {
    vi.mocked(activatePackageVersion).mockRejectedValue(toolProblem(code, status));
    const { root } = await open();
    findByText('切换', 'button', rowOf(root, '1.0.0'))?.click();
    await flush();
    // 重新取回来：这个版本被吊销了，或者已经清理掉
    const current = installedVersion('1.1.0', { status: 'current', changes: null });
    const revoked = installedVersion('1.0.0', { status: 'revoked', revocation: REVOCATION });
    const versions = kept ? [current, revoked] : [current];
    vi.mocked(getToolPackage).mockResolvedValue(toolPackage({ version: '1.1.0', versions }));
    dialogButton('切换').click();
    await vi.waitFor(() =>
      expect(rowOf(root, '1.0.0')?.querySelector('button') ?? null).toBeNull(),
    );
    expect(getToolPackage).toHaveBeenCalledTimes(2);
    expect(dialog().querySelector('.el-dialog__title')?.textContent).toBe('切换到 1.0.0');
    expect(dialog().querySelector('.el-alert__title')?.textContent).toBe(reason);
    expect(textOf(dialog().querySelector('.revocation-note__text'))).toBe(
      kept ? '有漏洞：有注入漏洞' : '',
    );
    expect(dialogButton('切换').disabled).toBe(true);
    expect(messageTexts()).toEqual([]);
  });

  it('can switch again after other failures, showing the changes read meanwhile', async () => {
    vi.mocked(activatePackageVersion)
      .mockRejectedValueOnce(toolProblem('PACKAGE_ARCHIVE_UNAVAILABLE', 503))
      .mockResolvedValue(packageTool('t1'));
    const { root } = await open();
    findByText('切换', 'button', rowOf(root, '1.0.0'))?.click();
    await flush();
    const changes = permissionDiff([permissionChange('memory', { before: 256, after: 128 })]);
    vi.mocked(getToolPackage).mockResolvedValue(
      toolPackage({ version: '1.2.0', versions: [installedVersion('1.0.0', { changes })] }),
    );
    dialogButton('切换').click();
    await vi.waitFor(() =>
      expect(textOf(dialog().querySelector('.permission-changes'))).toBe('内存上限256 MB→128 MB'),
    );
    expect(dialog().querySelector('.el-alert__title')?.textContent).toBe('读不到已安装的包');
    dialogButton('切换').click();
    await vi.waitFor(() => expect(messageTexts()).toContain('已切换到 1.0.0'));
  });

  it('cannot be closed while switching', async () => {
    let fail: (error: unknown) => void = () => undefined;
    vi.mocked(activatePackageVersion).mockReturnValue(
      new Promise((_, reject) => {
        fail = reject;
      }),
    );
    const { root } = await open();
    findByText('切换', 'button', rowOf(root, '1.0.0'))?.click();
    await flush();
    await expectLocked('切换');
    fail(toolProblem('PACKAGE_ARCHIVE_UNAVAILABLE', 503));
    await vi.waitFor(() => expect(dialog().textContent).toContain('读不到已安装的包'));
    expect(dialogButton('取消').disabled).toBe(false);
  });
});

describe('PackageVersionsTab upgrades', () => {
  beforeEach(() => {
    vi.mocked(getStoreStatus).mockReset().mockResolvedValue(storeStatus());
    vi.mocked(getToolPackage)
      .mockReset()
      .mockResolvedValue(
        toolPackage({
          version: '1.0.0',
          upgrades: [storeVersionItem('2.0.0-beta.1'), storeVersionItem('1.2.0')],
        }),
      );
    vi.mocked(getStoreVersion)
      .mockReset()
      .mockImplementation((_id, version) =>
        Promise.resolve(storeVersion(version, { changes: EXPANDED_DIFF })),
      );
    vi.mocked(upgradePackage).mockReset().mockResolvedValue(packageTool('t1'));
  });

  afterEach(unmountAll);

  async function openUpgrade(root: HTMLElement): Promise<void> {
    findByText('升级到 1.2.0', 'button', root)?.click();
    await flush();
    await flush();
  }

  it('suggests the highest release and lists what the upgrade may newly do in red', async () => {
    const { root, onChanged } = await open();
    await openUpgrade(root);
    expect(getStoreVersion).toHaveBeenCalledWith(PACKAGE_ID, '1.2.0', expect.any(AbortSignal));
    const rows = [...dialog().querySelectorAll('.permission-changes__row')];
    expect(rows.map((row) => [...row.children].map(textOf))).toEqual([
      ['访问域名', 'files.example.test新增', '扩大'],
      ['依赖', 'httpx去掉'],
    ]);
    expect(rows[0]?.classList.contains('is-expanded')).toBe(true);
    dialogButton('升级').click();
    await vi.waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(upgradePackage).toHaveBeenCalledWith('t1', {
      version: '1.2.0',
      permissions_sha256: hash('e'),
    });
    expect(messageTexts()).toContain('已升级到 1.2.0');
  });

  it('can upgrade to a pre-release that was picked on purpose', async () => {
    const { root } = await open();
    await openUpgrade(root);
    const select = dialog().querySelector('.version-select');
    expect(optionTexts(select)).toEqual(['2.0.0-beta.1 预发布', '1.2.0']);
    await pickOption(select, '2.0.0-beta.1 预发布');
    await flush();
    expect(dialog().querySelector('.el-dialog__title')?.textContent).toBe('升级到 2.0.0-beta.1');
    dialogButton('升级').click();
    await vi.waitFor(() => expect(upgradePackage).toHaveBeenCalled());
    expect(vi.mocked(upgradePackage).mock.calls[0]?.[1].version).toBe('2.0.0-beta.1');
  });

  it('reads the permissions again when they changed meanwhile', async () => {
    vi.mocked(upgradePackage)
      .mockRejectedValueOnce(packageProblem('PERMISSIONS_CHANGED'))
      .mockResolvedValue(packageTool('t1'));
    const { root, onChanged } = await open();
    await openUpgrade(root);
    vi.mocked(getStoreVersion).mockResolvedValue(
      storeVersion('1.2.0', { changes: permissionDiff([]), permissions_sha256: hash('7') }),
    );
    dialogButton('升级').click();
    await vi.waitFor(() => expect(dialog().textContent).toContain('权限没有变化'));
    expect(dialog().textContent).toContain('权限有变化，请重新确认');
    dialogButton('升级').click();
    await vi.waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(vi.mocked(upgradePackage).mock.calls[1]?.[1].permissions_sha256).toBe(hash('7'));
  });

  it('keeps the reason and reads everything again when someone else upgraded first', async () => {
    vi.mocked(upgradePackage).mockRejectedValue(
      packageProblem('PACKAGE_VERSION_NOT_NEWER', [], '当前版本是 1.2.0'),
    );
    const { root, onChanged } = await open();
    await openUpgrade(root);
    vi.mocked(getToolPackage).mockResolvedValue(
      toolPackage({
        version: '1.2.0',
        versions: [installedVersion('1.2.0', { status: 'current', changes: null })],
      }),
    );
    const blocks = [{ code: 'PACKAGE_ALREADY_INSTALLED' as const, message: '已安装 1.2.0' }];
    vi.mocked(getStoreVersion).mockResolvedValue(storeVersion('1.2.0', { blocks }));
    dialogButton('升级').click();
    await vi.waitFor(() => expect(tagsOf(rowOf(root, '1.2.0'))).toEqual(['L1', '当前']));
    // 没有能升到的版本了，对话框要留着
    expect(findByText('升级到 1.2.0', 'button', root)).toBeUndefined();
    expect(onChanged).toHaveBeenCalledTimes(1);
    expect(dialog().querySelector('.el-alert__title')?.textContent).toBe(
      '只能升级到更高的版本：当前版本是 1.2.0',
    );
    expect(textOf(dialog().querySelector('.install-blocks'))).toBe('已安装 1.2.0');
    expect(dialogButton('升级').disabled).toBe(true);

    dialogButton('取消').click();
    await flush();
    expect(document.querySelector('.el-dialog')).toBeNull();
  });

  it('can upgrade again after a failure that has nothing to do with the version', async () => {
    vi.mocked(upgradePackage)
      .mockRejectedValueOnce(toolProblem('EXECUTOR_UNAVAILABLE', 503))
      .mockResolvedValue(packageTool('t1'));
    const { root } = await open();
    await openUpgrade(root);
    dialogButton('升级').click();
    await vi.waitFor(() => expect(getStoreVersion).toHaveBeenCalledTimes(2));
    await vi.waitFor(() => expect(dialogButton('升级').disabled).toBe(false));
    expect(dialog().textContent).toContain('执行服务暂时不可用');
    dialogButton('升级').click();
    await vi.waitFor(() => expect(messageTexts()).toContain('已升级到 1.2.0'));
  });

  it('cannot be closed while upgrading', async () => {
    vi.mocked(upgradePackage).mockReturnValue(new Promise(() => undefined));
    const { root } = await open();
    await openUpgrade(root);
    await expectLocked('升级');
  });

  it('says why a version could not be read, and reads it again', async () => {
    vi.mocked(getStoreVersion).mockRejectedValueOnce(toolProblem('STORE_UNREACHABLE', 502));
    const { root } = await open();
    await openUpgrade(root);
    expect(dialog().querySelector('.empty-state__text')?.textContent).toBe('连不上仓库');
    expect(dialogButton('升级').disabled).toBe(true);
    dialogButton('重试').click();
    await vi.waitFor(() => expect(dialog().querySelector('.permission-changes')).not.toBeNull());
    expect(dialog().querySelector('.empty-state')).toBeNull();
    expect(dialogButton('升级').disabled).toBe(false);
  });

  it('does not upgrade to a version that is blocked', async () => {
    const blocks = [{ code: 'STORE_INDEX_STALE' as const, message: '仓库目录已过期' }];
    vi.mocked(getStoreVersion).mockResolvedValue(storeVersion('1.2.0', { blocks }));
    const { root } = await open();
    await openUpgrade(root);
    expect(dialog().querySelector('.install-blocks')?.textContent).toBe('仓库目录已过期');
    expect(dialogButton('升级').disabled).toBe(true);
  });

  it('has no upgrade when the platform no longer has a store', async () => {
    vi.mocked(getStoreStatus).mockRejectedValue(toolProblem('STORE_NOT_ENABLED', 404));
    const { root } = await open();
    expect(findByText('升级到 1.2.0', 'button', root)).toBeUndefined();
  });
});
