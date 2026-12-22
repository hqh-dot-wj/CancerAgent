import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  deleteProvider,
  listEmbeddingSpaces,
  listModels,
  listPresets,
  listProviderReferences,
  listProviders,
  listRoutes,
  setProviderEnabled,
  updateProvider,
} from '@/api/modelHub';
import { findByText, flush, mount, probeTableColumns, typeInto, unmountAll } from '@/testing';
import {
  confirmBox,
  confirmMessage,
  confirmOk,
  confirmReferences,
  credential,
  dialog,
  endpoint,
  expand,
  inputNamed,
  messageTexts,
  preset,
  problem,
  provider,
  reference,
  rowButton,
} from '../shared/fixtures';
import ProvidersView from '../ProvidersView.vue';

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listPresets: vi.fn(),
  listProviders: vi.fn(),
  listModels: vi.fn(),
  listRoutes: vi.fn(),
  listEmbeddingSpaces: vi.fn(),
  updateProvider: vi.fn(),
  setProviderEnabled: vi.fn(),
  deleteProvider: vi.fn(),
  listProviderReferences: vi.fn(),
}));

const MANAGER = { permissions: ['model.read', 'model.manage'] };
const READER = { permissions: ['model.read'] };
const BAD_REQUEST = 400;

const bailian = provider('prv_1', {
  name: '百炼',
  rerank_protocol: 'cohere_rerank',
  rerank_url: 'https://qwen.example.com/rerank',
  proxy_url: 'http://proxy:3128',
  rate_limits: { rpm: 600 },
  custom_header_names: ['X-Org'],
  credentials: [credential('c1'), credential('c2')],
});
const cluster = provider('prv_2', {
  name: 'GPU 集群',
  preset_key: 'vllm',
  hosting_type: 'self_hosted',
  status: 'disabled',
  endpoints: [endpoint('e1')],
});
const headersOnly = provider('prv_3', {
  name: '网关',
  auth_type: 'custom_headers',
  custom_header_names: ['X-Token'],
});

function rows(root: HTMLElement): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>('.el-table__body tr')];
}

async function openEdit(root: HTMLElement, index = 0): Promise<HTMLElement> {
  rowButton(rows(root)[index], '编辑')?.click();
  await flush();
  return dialog();
}

describe('ProvidersView row actions', () => {
  beforeEach(() => {
    vi.mocked(listPresets)
      .mockReset()
      .mockResolvedValue([preset('qwen', { display_name: '百炼预设' })]);
    vi.mocked(listProviders).mockReset().mockResolvedValue([bailian, cluster, headersOnly]);
    vi.mocked(listModels).mockReset().mockResolvedValue([]);
    vi.mocked(listRoutes).mockReset().mockResolvedValue([]);
    vi.mocked(listEmbeddingSpaces).mockReset().mockResolvedValue([]);
    vi.mocked(updateProvider).mockReset().mockResolvedValue(bailian);
    vi.mocked(setProviderEnabled).mockReset().mockResolvedValue(bailian);
    vi.mocked(deleteProvider).mockReset().mockResolvedValue(undefined);
    vi.mocked(listProviderReferences).mockReset().mockResolvedValue({ items: [] });
  });

  afterEach(unmountAll);

  it('offers edit, disable or enable and delete per row', async () => {
    const { root } = mount(ProvidersView, {}, MANAGER);
    await flush();
    const [first, second] = rows(root);

    expect(rowButton(first, '编辑')).toBeDefined();
    expect(rowButton(first, '停用')).toBeDefined();
    expect(rowButton(second, '启用')).toBeDefined();
    expect(rowButton(first, '删除')).toBeDefined();
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('renders nothing to act on without model.manage', async () => {
    mount(ProvidersView, {}, READER);
    await flush();

    expect(findByText('编辑')).toBeUndefined();
    expect(listProviders).not.toHaveBeenCalled();
    expect(listProviderReferences).not.toHaveBeenCalled();
  });

  it('edits with the preset, hosting and auth type read-only and sends only the changes', async () => {
    const { root } = mount(ProvidersView, {}, MANAGER);
    await flush();
    const box = await openEdit(root);

    expect(box.querySelector('.el-dialog__title')?.textContent).toBe('编辑供应商');
    expect(inputNamed('preset', box).value).toBe('百炼预设');
    expect(inputNamed('preset', box).disabled).toBe(true);
    expect(box.querySelector('.provider-form__auth .is-disabled')).not.toBeNull();
    expect(inputNamed('api_key', box)).toBeNull();
    expect(findByText('保存', 'button', box)?.hasAttribute('disabled')).toBe(true);

    typeInto(inputNamed('name', box), '百炼主账号');
    await expand(box, '高级');
    expect(box.querySelector('.provider-form__hosting .is-disabled')).not.toBeNull();
    typeInto(inputNamed('proxy_url', box), '  ');
    await flush();
    findByText('保存', 'button', box)?.click();
    await flush();

    expect(updateProvider).toHaveBeenCalledWith('prv_1', { name: '百炼主账号', proxy_url: null });
    await vi.waitFor(() => expect(messageTexts()).toContain('已保存'));
    expect(listProviders).toHaveBeenCalledTimes(2);
  });

  it('shows the saved header names and keeps them until a value is typed in', async () => {
    const { root } = mount(ProvidersView, {}, MANAGER);
    await flush();
    const box = await openEdit(root, 2);

    expect(inputNamed('header_name_0', box).value).toBe('X-Token');
    expect(inputNamed('header_value_0', box).value).toBe('');
    expect(inputNamed('header_value_0', box).placeholder).toBe('••••••');
    expect(box.querySelector('.header-list.is-required')).not.toBeNull();
    expect(findByText('保存', 'button', box)?.hasAttribute('disabled')).toBe(true);

    typeInto(inputNamed('header_value_0', box), 'secret');
    await flush();
    findByText('保存', 'button', box)?.click();
    await flush();

    expect(updateProvider).toHaveBeenCalledWith('prv_3', {
      custom_headers: { 'X-Token': 'secret' },
    });
  });

  it('asks for every value again once the headers are touched', async () => {
    const { root } = mount(ProvidersView, {}, MANAGER);
    await flush();
    const box = await openEdit(root, 2);
    findByText('添加请求头', 'button', box)?.click();
    await flush();
    typeInto(inputNamed('header_name_1', box), 'X-Org');
    typeInto(inputNamed('header_value_1', box), 'acme');
    await flush();
    findByText('保存', 'button', box)?.click();

    await vi.waitFor(() =>
      expect(box.querySelector('.header-list')?.textContent).toContain('名称和值都要填写'),
    );
    expect(updateProvider).not.toHaveBeenCalled();
  });

  it('clears the extra headers when all of them are removed', async () => {
    const { root } = mount(ProvidersView, {}, MANAGER);
    await flush();
    const box = await openEdit(root);
    await expand(box, '高级');

    expect(inputNamed('header_name_0', box).value).toBe('X-Org');
    box.querySelector<HTMLButtonElement>('.header-list__row button[aria-label="移除"]')?.click();
    await flush();
    findByText('保存', 'button', box)?.click();
    await flush();

    expect(updateProvider).toHaveBeenCalledWith('prv_1', { custom_headers: null });
  });

  it('shows the header error under the headers', async () => {
    vi.mocked(updateProvider).mockRejectedValue(
      problem('MODEL_CUSTOM_HEADERS_REQUIRED', BAD_REQUEST),
    );
    const { root } = mount(ProvidersView, {}, MANAGER);
    await flush();
    const box = await openEdit(root, 2);
    typeInto(inputNamed('header_name_0', box), 'X-Token');
    typeInto(inputNamed('header_value_0', box), 'secret');
    await flush();
    findByText('保存', 'button', box)?.click();

    await vi.waitFor(() =>
      expect(box.querySelector('.header-list')?.textContent).toContain(
        '自定义请求头鉴权至少要有一个请求头',
      ),
    );
  });

  it('says how many models stop working before disabling', async () => {
    vi.mocked(listProviderReferences).mockResolvedValue({
      items: [
        reference('model', 'm1', { label: '千问 Plus', field: 'provider_id' }),
        reference('model', 'm2', { label: '千问 Max', field: 'provider_id' }),
      ],
    });
    const { root } = mount(ProvidersView, {}, MANAGER);
    await flush();

    rowButton(rows(root)[0], '停用')?.click();
    const box = await confirmBox();
    expect(confirmMessage(box)).toBe('名下 2 个模型都将不能调用。');
    expect(confirmReferences(box)).toEqual(['模型 千问 Max 供应商', '模型 千问 Plus 供应商']);
    confirmOk(box)?.click();
    await flush();

    expect(setProviderEnabled).toHaveBeenCalledWith('prv_1', false);
  });

  it('enables a disabled provider without a confirmation', async () => {
    const { root } = mount(ProvidersView, {}, MANAGER);
    await flush();

    rowButton(rows(root)[1], '启用')?.click();
    await flush();

    expect(setProviderEnabled).toHaveBeenCalledWith('prv_2', true);
    expect(listProviderReferences).not.toHaveBeenCalled();
  });

  it('refuses to delete a provider that still has models', async () => {
    vi.mocked(listProviderReferences).mockResolvedValue({
      items: [reference('model', 'm1', { label: '千问 Plus', field: 'provider_id' })],
    });
    const { root } = mount(ProvidersView, {}, MANAGER);
    await flush();

    rowButton(rows(root)[0], '删除')?.click();
    const box = await confirmBox();
    expect(confirmMessage(box)).toBe('1 个模型在用，不能删除。');
    expect(confirmOk(box)).toBeNull();
    expect(deleteProvider).not.toHaveBeenCalled();
  });

  it('names the credentials and nodes deleted along with an empty provider', async () => {
    const { root } = mount(ProvidersView, {}, MANAGER);
    await flush();

    rowButton(rows(root)[0], '删除')?.click();
    let box = await confirmBox();
    expect(confirmMessage(box)).toBe('删除后不能恢复。同时删除 2 把凭据。');
    box.querySelector<HTMLButtonElement>('.el-dialog__footer button')?.click();
    await flush();

    rowButton(rows(root)[1], '删除')?.click();
    box = await confirmBox();
    expect(confirmMessage(box)).toBe('删除后不能恢复。同时删除 1 个节点。');
    confirmOk(box)?.click();
    await flush();
    expect(deleteProvider).toHaveBeenCalledWith('prv_2');
    await vi.waitFor(() => expect(messageTexts()).toContain('已删除'));
  });
});
