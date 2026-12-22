import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createProvider, type ProviderPresetOut } from '@/api/modelHub';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import {
  dialog,
  expand,
  formItem,
  inputNamed,
  messageTexts,
  optionTexts,
  pickOption,
  preset,
  problem,
  provider,
  typeNumber,
} from '../shared/fixtures';
import ProviderCreateDialog from './ProviderCreateDialog.vue';

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  createProvider: vi.fn(),
}));

const MANAGER = { permissions: ['model.read', 'model.manage'] };

const qwen = preset('qwen', {
  display_name: '阿里云百炼',
  embed_protocol: 'openai_compat',
  rerank_protocol: 'cohere_rerank',
  default_rerank_url: 'https://qwen.example.com/rerank',
  dialect: 'qwen',
  embed_batch_limit: 10,
  default_rate_limits: { rpm: 120, burst: 2 },
});
const gateway = preset('gateway', {
  display_name: '企业网关',
  auth_type: 'custom_headers',
  hosting_type: 'self_hosted',
  data_residency: 'internal',
  dialect: 'vllm',
});

function open(presets: ProviderPresetOut[] = [qwen, gateway]) {
  const onCreated = vi.fn();
  mount(ProviderCreateDialog, { modelValue: true, presets, onCreated }, MANAGER);
  return { onCreated };
}

function selectIn(box: HTMLElement, name: string): Element | null {
  return box.querySelector(`.provider-form__${name}`);
}

function selected(box: HTMLElement, name: string): string {
  return selectIn(box, name)?.querySelector('.el-select__placeholder')?.textContent?.trim() ?? '';
}

function disabledOptions(select: Element | null): string[] {
  const listId = select?.querySelector('input')?.getAttribute('aria-controls');
  const list = listId ? document.getElementById(listId) : null;
  return [...(list?.querySelectorAll('.el-select-dropdown__item.is-disabled') ?? [])].map(
    (item) => item.textContent?.trim() ?? '',
  );
}

function errorOf(item: HTMLElement | undefined): string {
  return item?.querySelector('.el-form-item__error')?.textContent?.trim() ?? '';
}

describe('ProviderCreateDialog', () => {
  beforeEach(() => {
    vi.mocked(createProvider).mockReset().mockResolvedValue(provider('prv_9'));
  });

  afterEach(unmountAll);

  it('fills the advanced fields from the preset and keeps cloud presets off self-hosted', async () => {
    open();
    await flush();
    const box = dialog();
    await pickOption(selectIn(box, 'preset'), '阿里云百炼');
    await expand(box, '高级');

    expect(selected(box, 'hosting')).toBe('国内云');
    expect(selected(box, 'dialect')).toBe('通义千问');
    expect(selected(box, 'embed-protocol')).toBe('OpenAI 兼容');
    expect(selected(box, 'rerank-protocol')).toBe('Cohere Rerank');
    expect(inputNamed('embed_batch_limit', box).value).toBe('10');
    expect(inputNamed('rerank_url', box).value).toBe('https://qwen.example.com/rerank');
    expect(inputNamed('rpm', box).value).toBe('');
    expect(inputNamed('rpm', box).placeholder).toBe('120');
    expect(inputNamed('burst', box).placeholder).toBe('2');
    expect(disabledOptions(selectIn(box, 'hosting'))).toEqual(['自建']);
    expect(optionTexts(selectIn(box, 'auth'))).not.toContain('mTLS');
  });

  it('sends what was changed in the advanced section', async () => {
    const { onCreated } = open();
    await flush();
    const box = dialog();
    await pickOption(selectIn(box, 'preset'), '阿里云百炼');
    typeInto(inputNamed('name', box), '百炼');
    await expand(box, '高级');
    await pickOption(selectIn(box, 'dialect'), 'DeepSeek');
    await pickOption(selectIn(box, 'hosting'), '海外云');
    await typeNumber(inputNamed('embed_batch_limit', box), '64');
    await typeNumber(inputNamed('rpm', box), '120');
    findByText('新建', 'button', box)?.click();
    await flush();

    expect(createProvider).toHaveBeenCalledWith(
      expect.objectContaining({
        preset_key: 'qwen',
        hosting_type: 'overseas_cloud',
        dialect: 'deepseek',
        embed_protocol: 'openai_compat',
        rerank_protocol: 'cohere_rerank',
        embed_batch_limit: 64,
        rate_limits: { rpm: 120 },
      }),
    );
    await vi.waitFor(() => expect(onCreated).toHaveBeenCalled());
  });

  it('asks for headers instead of an API key when authenticating with custom headers', async () => {
    open();
    await flush();
    const box = dialog();
    await pickOption(selectIn(box, 'preset'), '企业网关');
    typeInto(inputNamed('name', box), '网关');
    await flush();

    expect(inputNamed('api_key', box)).toBeNull();
    const headers = formItem(box, '自定义请求头');
    expect(headers?.closest('.el-collapse')).toBeNull();
    expect(headers?.classList.contains('is-required')).toBe(true);
    expect(box.querySelectorAll('[name^="header_name_"]')).toHaveLength(1);

    findByText('新建', 'button', box)?.click();
    await vi.waitFor(() =>
      expect(errorOf(formItem(box, '自定义请求头'))).toBe('至少添加一个请求头'),
    );
    expect(createProvider).not.toHaveBeenCalled();

    typeInto(inputNamed('header_name_0', box), 'X-Gateway Key:');
    await flush();
    expect(inputNamed('header_name_0', box).value).toBe('X-GatewayKey');
    expect(errorOf(formItem(box, '自定义请求头'))).toBe('');
    typeInto(inputNamed('header_value_0', box), 'gk-1');
    await flush();
    findByText('添加请求头', 'button', box)?.click();
    await flush();
    typeInto(inputNamed('header_name_1', box), 'X-Team');
    typeInto(inputNamed('header_value_1', box), 'kb');
    await flush();
    findByText('新建', 'button', box)?.click();
    await flush();

    expect(createProvider).toHaveBeenCalledWith(
      expect.objectContaining({
        auth_type: 'custom_headers',
        custom_headers: { 'X-GatewayKey': 'gk-1', 'X-Team': 'kb' },
      }),
    );
    expect(vi.mocked(createProvider).mock.calls[0]?.[0]).not.toHaveProperty('initial_api_key');
  });

  it('opens the advanced section when an extra header is half filled', async () => {
    open();
    await flush();
    const box = dialog();
    await pickOption(selectIn(box, 'preset'), '阿里云百炼');
    typeInto(inputNamed('name', box), '百炼');
    const headers = formItem(box, '自定义请求头');
    expect(headers?.closest('.el-collapse')).not.toBeNull();
    expect(headers?.classList.contains('is-required')).toBe(false);
    typeInto(inputNamed('header_name_0', box), 'X-Team');
    await flush();
    findByText('新建', 'button', box)?.click();

    await vi.waitFor(() => expect(errorOf(formItem(box, '自定义请求头'))).toBe('名称和值都要填写'));
    expect(box.querySelector('.el-collapse-item__header')?.classList.contains('is-active')).toBe(
      true,
    );
    expect(createProvider).not.toHaveBeenCalled();

    box.querySelector<HTMLButtonElement>('button[aria-label="移除"]')?.click();
    await flush();
    findByText('新建', 'button', box)?.click();
    await flush();
    expect(vi.mocked(createProvider).mock.calls[0]?.[0]).not.toHaveProperty('custom_headers');
  });

  it('shows the backend header and auth type errors', async () => {
    vi.mocked(createProvider).mockRejectedValueOnce(problem('MODEL_CUSTOM_HEADERS_REQUIRED'));
    open();
    await flush();
    const box = dialog();
    await pickOption(selectIn(box, 'preset'), '企业网关');
    typeInto(inputNamed('name', box), '网关');
    typeInto(inputNamed('header_name_0', box), 'X-Key');
    typeInto(inputNamed('header_value_0', box), 'v');
    await flush();
    findByText('新建', 'button', box)?.click();
    await vi.waitFor(() =>
      expect(errorOf(formItem(box, '自定义请求头'))).toBe('自定义请求头鉴权至少要有一个请求头'),
    );

    vi.mocked(createProvider).mockRejectedValueOnce(problem('MODEL_AUTH_TYPE_UNSUPPORTED'));
    findByText('新建', 'button', box)?.click();
    await vi.waitFor(() => expect(messageTexts()).toContain('不支持这种鉴权方式'));
    expect(errorOf(formItem(box, '自定义请求头'))).toBe('');
  });
});
