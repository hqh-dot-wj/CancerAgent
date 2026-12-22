import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  deleteCredential,
  listEmbeddingSpaces,
  listModels,
  listRoutes,
  type ProviderOut,
  rotateCredential,
  setCredentialEnabled,
  testCredential,
  updateCredential,
} from '@/api/modelHub';
import { findByText, flush, menuItemOf, mount, typeInto, unmountAll } from '@/testing';
import {
  confirmBox,
  confirmMessage,
  confirmOk,
  credential,
  dialog,
  drawer,
  inputNamed,
  messageTexts,
  model,
  problem,
  provider,
  rowButton,
  typeNumber,
} from '../shared/fixtures';
import ProviderDrawer from './ProviderDrawer.vue';

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: vi.fn(),
  listRoutes: vi.fn(),
  listEmbeddingSpaces: vi.fn(),
  updateCredential: vi.fn(),
  setCredentialEnabled: vi.fn(),
  rotateCredential: vi.fn(),
  testCredential: vi.fn(),
  deleteCredential: vi.fn(),
}));

const MANAGER = { permissions: ['model.read', 'model.manage'] };
const READER = { permissions: ['model.read'] };
const FAILURES = 3;
const BAD_REQUEST = 400;

const healthy = credential('c1', { label: 'main' });
const broken = credential('c2', {
  label: 'old',
  status: 'invalid',
  consecutive_failures: FAILURES,
  last_error: '401 Unauthorized',
});
const recovered = credential('c3', { label: 'fresh', last_error: '旧错误' });
const bailian = provider('prv_1', { name: '百炼', credentials: [healthy, broken, recovered] });

function open(target: ProviderOut = bailian, viewer = MANAGER): HTMLElement {
  mount(ProviderDrawer, { modelValue: true, provider: target }, viewer);
  return drawer();
}

function credentialRows(box: HTMLElement): HTMLElement[] {
  return [...box.querySelectorAll<HTMLElement>('.credential-table .el-table__body tr')];
}

function cells(row: HTMLElement | undefined): string[] {
  return [...(row?.querySelectorAll('td') ?? [])].map((cell) => cell.textContent?.trim() ?? '');
}

describe('ProviderDrawer credential actions', () => {
  beforeEach(() => {
    vi.mocked(listModels)
      .mockReset()
      .mockResolvedValue([
        model('m1', { display_name: '千问 Plus', provider_id: 'prv_1' }),
        model('m9', { display_name: '别家', provider_id: 'prv_9' }),
      ]);
    vi.mocked(listRoutes).mockReset().mockResolvedValue([]);
    vi.mocked(listEmbeddingSpaces).mockReset().mockResolvedValue([]);
    vi.mocked(updateCredential).mockReset().mockResolvedValue(healthy);
    vi.mocked(setCredentialEnabled).mockReset().mockResolvedValue(healthy);
    vi.mocked(rotateCredential).mockReset().mockResolvedValue(healthy);
    vi.mocked(testCredential).mockReset();
    vi.mocked(deleteCredential).mockReset().mockResolvedValue(undefined);
  });

  afterEach(unmountAll);

  it('shows failures and the last error only while the credential keeps failing', async () => {
    const box = open();
    await flush();
    const [first, second, third] = credentialRows(box).map(cells);

    expect(first?.slice(6, 8)).toEqual(['—', '—']);
    expect(second?.slice(6, 8)).toEqual(['3', '401 Unauthorized']);
    expect(third?.slice(6, 8)).toEqual(['—', '—']);
  });

  it('renders no credential actions without model.manage', async () => {
    const box = open(bailian, READER);
    await flush();

    for (const text of ['编辑', '测试', '换 Key', '停用', '启用', '删除']) {
      expect(rowButton(credentialRows(box)[0], text), text).toBeUndefined();
    }
  });

  it('recovers an invalid credential with enable, without a confirmation', async () => {
    const changed = vi.fn();
    mount(ProviderDrawer, { modelValue: true, provider: bailian, onChanged: changed }, MANAGER);
    await flush();
    const row = credentialRows(drawer())[1];
    expect(rowButton(row, '停用')).toBeUndefined();

    rowButton(row, '启用')?.click();
    await flush();

    expect(setCredentialEnabled).toHaveBeenCalledWith(
      { providerId: 'prv_1', credentialId: 'c2' },
      true,
    );
    await vi.waitFor(() => expect(messageTexts()).toContain('已启用'));
    expect(changed).toHaveBeenCalled();
  });

  it('warns when disabling the only healthy credential', async () => {
    const lonely = provider('prv_1', { credentials: [healthy, broken] });
    const box = open(lonely);
    await flush();

    rowButton(credentialRows(box)[0], '停用')?.click();
    const confirm = await confirmBox();
    expect(confirmMessage(confirm)).toBe('不再使用这把 Key。供应商下的模型都将调用失败。');
    confirmOk(confirm)?.click();
    await flush();
    expect(setCredentialEnabled).toHaveBeenCalledWith(
      { providerId: 'prv_1', credentialId: 'c1' },
      false,
    );
  });

  it('keeps the warning out while another credential is healthy, and deletes without references', async () => {
    const box = open();
    await flush();

    rowButton(credentialRows(box)[0], '删除')?.click();
    const confirm = await confirmBox();
    expect(confirmMessage(confirm)).toBe('删除后不能恢复。');
    confirmOk(confirm)?.click();
    await flush();

    expect(deleteCredential).toHaveBeenCalledWith({ providerId: 'prv_1', credentialId: 'c1' });
    await vi.waitFor(() => expect(messageTexts()).toContain('已删除'));
  });

  it('edits the label and weight and sends only those', async () => {
    const box = open();
    await flush();
    rowButton(credentialRows(box)[0], '编辑')?.click();
    await flush();
    const form = dialog();

    expect(inputNamed('secret_prefix', form).disabled).toBe(true);
    typeInto(inputNamed('label', form), 'primary-2');
    await typeNumber(inputNamed('weight', form), '300');
    findByText('保存', 'button', form)?.click();
    await flush();

    expect(updateCredential).toHaveBeenCalledWith(
      { providerId: 'prv_1', credentialId: 'c1' },
      { label: 'primary-2', weight: 300 },
    );
  });

  it('replaces the key after saying the new one takes effect at once', async () => {
    const box = open();
    await flush();
    rowButton(credentialRows(box)[1], '换 Key')?.click();
    await flush();
    const form = dialog();

    expect(form.textContent).toContain('保存后立即改用新 Key。');
    typeInto(inputNamed('api_key', form), ' sk-new ');
    await flush();
    findByText('保存', 'button', form)?.click();
    await flush();

    expect(rotateCredential).toHaveBeenCalledWith(
      { providerId: 'prv_1', credentialId: 'c2' },
      { api_key: 'sk-new' },
    );
    await vi.waitFor(() => expect(messageTexts()).toContain('已换 Key'));
  });

  it('tests one credential against a model of this provider', async () => {
    vi.mocked(testCredential).mockResolvedValue({
      ok: true,
      model_id: 'm1',
      category: 'llm',
      latency_ms: 88.4,
      detail: 'ok',
      credential_id: 'c1',
    });
    const box = open();
    await flush();
    const trigger = credentialRows(box)[0]?.querySelector('.credential-table__test');

    expect(menuItemOf(trigger, '别家')).toBeUndefined();
    menuItemOf(trigger, '千问 Plus')?.click();
    await flush();

    expect(testCredential).toHaveBeenCalledWith({ providerId: 'prv_1', credentialId: 'c1' }, 'm1');
    await vi.waitFor(() => expect(messageTexts()).toContain('连通正常，耗时 88 ms'));
  });

  it('explains a test model that belongs to another provider', async () => {
    vi.mocked(testCredential).mockRejectedValue(
      problem('CREDENTIAL_TEST_MODEL_MISMATCH', BAD_REQUEST),
    );
    const box = open();
    await flush();
    const trigger = credentialRows(box)[0]?.querySelector('.credential-table__test');
    menuItemOf(trigger, '千问 Plus')?.click();

    await vi.waitFor(() => expect(messageTexts()).toContain('这个模型不属于该供应商'));
  });
});
