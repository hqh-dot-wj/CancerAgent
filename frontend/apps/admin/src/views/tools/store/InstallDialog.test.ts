import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { installPackage } from '@/api/packages';
import { getStoreVersion } from '@/api/store';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import {
  dialog,
  formItem,
  inputNamed,
  messageTexts,
  optionTexts,
  pickOption,
} from '../../models/shared/fixtures';
import { hash, toolProblem } from '../fixtures';
import {
  dialogButton,
  expectLocked,
  PACKAGE_ID,
  packageProblem,
  packageTool,
  permissions,
  storePackage,
  storeVersion,
  storeVersionItem,
} from '../package/packageFixtures';
import InstallDialog from './InstallDialog.vue';

vi.mock('@/api/store', async (original) => ({
  ...(await original<typeof import('@/api/store')>()),
  getStoreVersion: vi.fn(),
}));

vi.mock('@/api/packages', async (original) => ({
  ...(await original<typeof import('@/api/packages')>()),
  installPackage: vi.fn(),
}));

const PKG = storePackage({
  versions: [
    storeVersionItem('2.0.0-beta.1'),
    storeVersionItem('1.1.0'),
    storeVersionItem('1.0.0'),
    storeVersionItem('0.9.0', { status: 'withdrawn' }),
    storeVersionItem('0.8.0', { status: 'revoked' }),
  ],
});

async function open(version = '1.1.0') {
  const onInstalled = vi.fn();
  const onFailed = vi.fn();
  const mounted = mount(InstallDialog, {
    modelValue: true,
    'onUpdate:modelValue': (value: boolean) => {
      mounted.props.modelValue = value;
    },
    pkg: PKG,
    version,
    onInstalled,
    onFailed,
  });
  await flush();
  await flush();
  return { ...mounted, onInstalled, onFailed };
}

function submitButton(): HTMLButtonElement {
  return dialogButton('安装');
}

function versionSelect(): Element | null | undefined {
  return formItem(dialog(), '版本')?.querySelector('.version-select');
}

describe('InstallDialog', () => {
  beforeEach(() => {
    vi.mocked(getStoreVersion)
      .mockReset()
      .mockImplementation((_id, version) => Promise.resolve(storeVersion(version)));
    vi.mocked(installPackage).mockReset();
  });

  afterEach(unmountAll);

  it('shows what the chosen version may do and the risk before installing', async () => {
    await open();
    expect(dialog().querySelector('.el-dialog__title')?.textContent).toBe('安装「订单工具」');
    expect(inputNamed('name', dialog()).value).toBe('订单工具');
    expect(optionTexts(versionSelect())).toEqual(['2.0.0-beta.1 预发布', '1.1.0', '1.0.0']);
    const summary = dialog().querySelector('.permission-summary')?.textContent ?? '';
    for (const part of ['L1', 'api.example.test', 'refund', '60 秒', '256 MB', 'api_key']) {
      expect(summary).toContain(part);
    }
    expect(dialog().textContent).toContain(
      '安装后，包里的代码会在沙箱里运行，能访问上面列出的域名',
    );
  });

  it('installs the confirmed version under the given name', async () => {
    vi.mocked(installPackage).mockResolvedValue(packageTool('t9'));
    const { onInstalled, props } = await open('1.0.0');
    typeInto(inputNamed('name', dialog()), ' 订单查询 ');
    await flush();
    submitButton().click();
    await vi.waitFor(() => expect(onInstalled).toHaveBeenCalled());
    expect(installPackage).toHaveBeenCalledWith(
      {
        package_id: PACKAGE_ID,
        version: '1.0.0',
        permissions_sha256: hash('e'),
        name: '订单查询',
      },
      expect.any(String),
    );
    expect(onInstalled.mock.calls[0]?.[0]).toMatchObject({ id: 't9' });
    expect(messageTexts()).toContain('已安装，填好配置后启用');
    expect(props.modelValue).toBe(false);
  });

  it('lists every reason a version cannot be installed, and does not submit', async () => {
    vi.mocked(getStoreVersion).mockImplementation((_id, version) =>
      Promise.resolve(
        storeVersion(version, {
          blocks:
            version === '1.1.0'
              ? [
                  { code: 'PACKAGE_TOO_NEW', message: '发布满 24 小时才能安装' },
                  { code: 'PACKAGE_INCOMPATIBLE', message: '要求平台 >=2，当前是 1.0.0' },
                ]
              : [],
        }),
      ),
    );
    await open();
    expect(
      [...dialog().querySelectorAll('.install-blocks li')].map((li) => li.textContent),
    ).toEqual(['发布满 24 小时才能安装', '要求平台 >=2，当前是 1.0.0']);
    expect(submitButton().disabled).toBe(true);

    await pickOption(versionSelect(), '1.0.0');
    await flush();
    expect(dialog().querySelector('.install-blocks')).toBeNull();
    expect(submitButton().disabled).toBe(false);
  });

  it('starts from the latest version when the chosen one is withdrawn', async () => {
    await open('0.9.0');
    expect(getStoreVersion).toHaveBeenLastCalledWith(PACKAGE_ID, '1.1.0', expect.any(AbortSignal));
  });

  it('asks for confirmation again when the permissions changed meanwhile', async () => {
    vi.mocked(installPackage)
      .mockRejectedValueOnce(packageProblem('PERMISSIONS_CHANGED'))
      .mockResolvedValue(packageTool('t9'));
    const { onInstalled } = await open();
    vi.mocked(getStoreVersion).mockResolvedValue(
      storeVersion('1.1.0', {
        permissions: permissions({ network: ['new.example.test'] }),
        permissions_sha256: hash('9'),
      }),
    );
    submitButton().click();
    await vi.waitFor(() => expect(dialog().textContent).toContain('new.example.test'));
    expect(dialog().textContent).toContain('权限有变化，请重新确认');
    expect(onInstalled).not.toHaveBeenCalled();

    submitButton().click();
    await vi.waitFor(() => expect(onInstalled).toHaveBeenCalled());
    const [first, second] = vi.mocked(installPackage).mock.calls;
    expect(second?.[0].permissions_sha256).toBe(hash('9'));
    expect(second?.[1]).toBe(first?.[1]);
  });

  it.each([
    ['PACKAGE_ALREADY_INSTALLED', '已安装 1.1.0', '这个包已经安装过了：已安装 1.1.0'],
    ['PACKAGE_NOT_INSTALLABLE', '这个版本已撤回', '这个版本不能安装：这个版本已撤回'],
    ['STORE_INDEX_STALE', '仓库目录已过期', '仓库目录已过期，同步成功后才能安装'],
  ] as const)(
    'reads the version again after %s and keeps the reason',
    async (code, now, reason) => {
      vi.mocked(installPackage).mockRejectedValue(packageProblem(code, [], now));
      const { onFailed } = await open();
      const blocks = [{ code, message: now }];
      vi.mocked(getStoreVersion).mockResolvedValue(storeVersion('1.1.0', { blocks }));
      submitButton().click();
      await vi.waitFor(() =>
        expect(dialog().querySelector('.install-blocks')?.textContent).toBe(now),
      );
      expect(onFailed).toHaveBeenCalledTimes(1);
      expect(dialog().querySelector('.el-alert__title')?.textContent).toBe(reason);
      expect(submitButton().disabled).toBe(true);
    },
  );

  it('says why the version could not be read, next to why installing failed', async () => {
    vi.mocked(getStoreVersion).mockRejectedValueOnce(toolProblem('STORE_UNREACHABLE', 502));
    await open();
    expect(dialog().querySelector('.empty-state__text')?.textContent).toBe('连不上仓库');
    expect(submitButton().disabled).toBe(true);
    findByText('重试', 'button', dialog())?.click();
    await vi.waitFor(() => expect(submitButton().disabled).toBe(false));
    expect(dialog().querySelector('.empty-state')).toBeNull();

    vi.mocked(installPackage).mockRejectedValue(packageProblem('PERMISSIONS_CHANGED'));
    vi.mocked(getStoreVersion).mockRejectedValue(toolProblem('STORE_VERSION_NOT_FOUND', 404));
    submitButton().click();
    await vi.waitFor(() =>
      expect(dialog().querySelector('.empty-state__text')?.textContent).toBe('仓库里没有这个版本'),
    );
    expect(dialog().querySelector('.el-alert__title')?.textContent).toBe('权限有变化，请重新确认');
  });

  it('cannot be closed while installing', async () => {
    let fail: (error: unknown) => void = () => undefined;
    vi.mocked(installPackage).mockReturnValue(
      new Promise((_, reject) => {
        fail = reject;
      }),
    );
    const { props } = await open();
    await expectLocked('安装');

    fail(packageProblem('PACKAGE_VERIFICATION_FAILED'));
    await vi.waitFor(() => expect(dialog().textContent).toContain('包没有通过校验'));
    expect(props.modelValue).toBe(true);
    expect(dialogButton('取消').disabled).toBe(false);
  });

  it('puts a duplicate name under the name field', async () => {
    vi.mocked(installPackage).mockRejectedValue(toolProblem('TOOL_NAME_DUPLICATE', 409));
    const { onFailed } = await open();
    submitButton().click();
    await vi.waitFor(() =>
      expect(formItem(dialog(), '名称')?.textContent).toContain('已有同名的工具'),
    );
    expect(dialog().querySelector('.el-alert')).toBeNull();
    expect(submitButton().disabled).toBe(false);
    expect(onFailed).not.toHaveBeenCalled();
  });

  it('lists the problems of an invalid package', async () => {
    vi.mocked(installPackage).mockRejectedValue(
      packageProblem('PACKAGE_INVALID', [
        { code: 'a', path: 'manifest.json', message: '缺少 operations' },
        { code: 'b', path: '', message: '文件太多' },
      ]),
    );
    await open();
    submitButton().click();
    await vi.waitFor(() => expect(dialog().querySelector('.el-alert')).not.toBeNull());
    expect(dialog().querySelector('.el-alert__title')?.textContent).toBe('包不合规');
    expect(
      [...dialog().querySelectorAll('.package-problem li')].map((li) => li.textContent),
    ).toEqual(['manifest.json：缺少 operations', '文件太多']);
  });

  it('adds the reason the server gives to the message', async () => {
    vi.mocked(installPackage).mockRejectedValue(
      packageProblem('PACKAGE_VERIFICATION_FAILED', [], 'sha256 对不上'),
    );
    await open();
    submitButton().click();
    await vi.waitFor(() =>
      expect(dialog().querySelector('.el-alert__title')?.textContent).toBe(
        '包没有通过校验：sha256 对不上',
      ),
    );
  });

  it.each([
    [{ network: [] }, '安装后，包里的代码会在沙箱里运行，不能访问网络'],
    [{ actions: [] }, '安装后，智能体会照技能的说明做事'],
  ])('names the risk that fits %j', async (extra, text) => {
    vi.mocked(getStoreVersion).mockResolvedValue(
      storeVersion('1.1.0', { permissions: permissions(extra) }),
    );
    await open();
    expect(dialog().textContent).toContain(text);
  });
});
