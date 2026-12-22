import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  addCredential,
  addEndpoint,
  createProvider,
  listEmbeddingSpaces,
  listModels,
  listPresets,
  listProviders,
  listRoutes,
} from '@/api/modelHub';
import { findByText, flush, mount, probeTableColumns, typeInto, unmountAll } from '@/testing';
import {
  credential,
  dialog,
  endpoint,
  inputNamed,
  messageTexts,
  pickOption,
  preset,
  provider,
} from '../shared/fixtures';
import ProvidersView from '../ProvidersView.vue';

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listPresets: vi.fn(),
  listProviders: vi.fn(),
  listModels: vi.fn(),
  listRoutes: vi.fn(),
  listEmbeddingSpaces: vi.fn(),
  createProvider: vi.fn(),
  addCredential: vi.fn(),
  addEndpoint: vi.fn(),
}));

const MANAGER = { permissions: ['model.read', 'model.manage'] };
const READER = { permissions: ['model.read'] };

const qwen = preset('qwen', {
  display_name: '阿里云百炼',
  rerank_protocol: 'cohere_rerank',
  default_rerank_url: 'https://qwen.example.com/rerank',
});
const baidu = preset('baidu-aip', {
  display_name: '百度智能云',
  auth_type: 'baidu_aip',
  chat_protocol: 'baidu_doc_parse',
  default_base_url: 'https://aip.baidubce.com',
});
const vllm = preset('vllm', { display_name: 'vLLM', hosting_type: 'self_hosted' });

const bailian = provider('prv_1', {
  name: '百炼',
  credentials: [
    credential('c1'),
    credential('c2', {
      status: 'cooldown',
      label: 'backup',
      cooldown_until: '2099-12-21T08:00:00Z',
    }),
  ],
});
const cluster = provider('prv_2', {
  name: 'GPU 集群',
  preset_key: 'vllm',
  hosting_type: 'self_hosted',
  data_residency: 'internal',
  endpoints: [endpoint('e1', { name: 'gpu-1' })],
});

function rows(root: HTMLElement): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>('.el-table__body tr')];
}

async function openCreate(): Promise<HTMLElement> {
  findByText('新建供应商')?.click();
  await flush();
  return dialog();
}

describe('ProvidersView', () => {
  beforeEach(() => {
    vi.mocked(listPresets).mockReset().mockResolvedValue([qwen, baidu, vllm]);
    vi.mocked(listProviders).mockReset().mockResolvedValue([bailian, cluster]);
    vi.mocked(createProvider).mockReset();
    vi.mocked(addCredential).mockReset();
    vi.mocked(addEndpoint).mockReset();
    vi.mocked(listModels).mockReset().mockResolvedValue([]);
    vi.mocked(listRoutes).mockReset().mockResolvedValue([]);
    vi.mocked(listEmbeddingSpaces).mockReset().mockResolvedValue([]);
  });

  afterEach(unmountAll);

  it('lists providers with their preset, residency and one tag per credential', async () => {
    const { root } = mount(ProvidersView, {}, MANAGER);
    await flush();

    expect(root.querySelector('h1')?.textContent).toBe('供应商');
    const [first, second] = rows(root);
    expect(first?.textContent).toContain('百炼');
    expect(first?.textContent).toContain('阿里云百炼');
    expect(first?.textContent).toContain('国内云');
    const tags = [...(first?.querySelectorAll('.el-tag') ?? [])].map((tag) => tag.textContent);
    expect(tags).toEqual(['正常', '冷却中', '正常']);
    expect(second?.textContent).toContain('自建');
    expect(second?.textContent).toContain('内网');
    expect(root.textContent).toContain('共 2 条');

    const probe = probeTableColumns();
    expect(probe.failures).toEqual([]);
    expect(probe.probed).toBeGreaterThan(0);
  });

  it('keeps the list and shows a message when a reload fails', async () => {
    const { root } = mount(ProvidersView, {}, MANAGER);
    await flush();
    vi.mocked(listProviders).mockRejectedValueOnce(
      new ProblemDetailError({
        type: 'about:blank',
        title: 'x',
        status: 503,
        code: 'MODEL_HUB_UNINITIALIZED',
      }),
    );
    rows(root)[0]?.click();
    await flush();
    findByText('添加凭据')?.click();
    await flush();
    vi.mocked(addCredential).mockResolvedValue(credential('c3'));
    typeInto(inputNamed('api_key', dialog()), 'sk-9');
    await flush();
    findByText('添加', 'button', dialog())?.click();

    await vi.waitFor(() => expect(messageTexts()).toContain('模型中心服务尚未完成初始化'));
    expect(rows(root)).toHaveLength(2);
    expect(listPresets).toHaveBeenCalledTimes(1);
  });

  it('neither requests nor offers creating without model.manage', async () => {
    const { root } = mount(ProvidersView, {}, READER);
    await flush();

    expect(listProviders).not.toHaveBeenCalled();
    expect(findByText('新建供应商')).toBeUndefined();
    expect(root.textContent).toContain('暂无供应商');
  });

  it('fills the defaults from the preset and creates the provider with an API key', async () => {
    vi.mocked(createProvider).mockResolvedValue(provider('prv_3', { name: '新百炼' }));
    mount(ProvidersView, {}, MANAGER);
    await flush();
    const box = await openCreate();
    const submit = findByText('新建', 'button', box);
    expect(submit?.hasAttribute('disabled')).toBe(true);

    await pickOption(box.querySelector('.provider-form__preset'), '阿里云百炼');
    expect(inputNamed('base_url', box).value).toBe('https://qwen.example.com/v1');
    expect(inputNamed('rerank_url', box).value).toBe('https://qwen.example.com/rerank');
    expect(inputNamed('api_key', box)).not.toBeNull();
    expect(inputNamed('secret_key', box)).toBeNull();
    typeInto(inputNamed('name', box), ' 新百炼 ');
    typeInto(inputNamed('api_key', box), 'sk-123');
    typeInto(inputNamed('base_url', box), 'https://proxy.example.com/v1');
    await flush();
    submit?.click();
    await flush();

    expect(createProvider).toHaveBeenCalledWith({
      preset_key: 'qwen',
      name: '新百炼',
      base_url: 'https://proxy.example.com/v1',
      auth_type: 'bearer',
      chat_protocol: 'openai_compat',
      data_residency: 'domestic',
      hosting_type: 'domestic_cloud',
      rerank_protocol: 'cohere_rerank',
      dialect: 'standard',
      embed_batch_limit: 32,
      rerank_url: 'https://qwen.example.com/rerank',
      initial_api_key: 'sk-123',
    });
    await vi.waitFor(() => expect(messageTexts()).toContain('已新建'));
    expect(listProviders).toHaveBeenCalledTimes(2);
  });

  it('asks for both Baidu keys and joins them into JSON', async () => {
    vi.mocked(createProvider).mockResolvedValue(provider('prv_4'));
    mount(ProvidersView, {}, MANAGER);
    await flush();
    const box = await openCreate();

    await pickOption(box.querySelector('.provider-form__preset'), '百度智能云');
    expect(inputNamed('api_key', box)).not.toBeNull();
    expect(inputNamed('secret_key', box)).not.toBeNull();
    expect(inputNamed('rerank_url', box)).toBeNull();
    typeInto(inputNamed('name', box), '百度');
    typeInto(inputNamed('api_key', box), 'my-ak');
    await flush();
    findByText('新建', 'button', box)?.click();
    await vi.waitFor(() => expect(box.textContent).toContain('两项都要填写'));
    expect(createProvider).not.toHaveBeenCalled();

    typeInto(inputNamed('secret_key', box), 'my-sk');
    await flush();
    expect(box.textContent).not.toContain('两项都要填写');
    findByText('新建', 'button', box)?.click();
    await flush();

    expect(createProvider).toHaveBeenCalledWith(
      expect.objectContaining({
        preset_key: 'baidu-aip',
        auth_type: 'baidu_aip',
        initial_api_key: '{"api_key":"my-ak","secret_key":"my-sk"}',
      }),
    );
  });

  it('shows the error text when creating fails', async () => {
    vi.mocked(createProvider).mockRejectedValue(
      new ProblemDetailError({
        type: 'about:blank',
        title: 'bad',
        status: 400,
        code: 'INVALID_BAIDU_AIP_CREDENTIAL',
      }),
    );
    mount(ProvidersView, {}, MANAGER);
    await flush();
    const box = await openCreate();
    await pickOption(box.querySelector('.provider-form__preset'), '阿里云百炼');
    typeInto(inputNamed('name', box), '百炼');
    await flush();
    findByText('新建', 'button', box)?.click();

    await vi.waitFor(() =>
      expect(messageTexts()).toContain('百度凭据要同时有 API Key 和 Secret Key'),
    );
  });

  it('opens the drawer with credentials, and nodes only for self-hosted providers', async () => {
    const { root } = mount(ProvidersView, {}, MANAGER);
    await flush();

    rows(root)[0]?.click();
    await flush();
    const drawer = document.querySelector<HTMLElement>('.el-drawer') as HTMLElement;
    expect(drawer.querySelector('h2')?.textContent).toBe('百炼');
    expect(drawer.querySelector('.provider-drawer__credentials')?.textContent).toContain('sk-ab…');
    expect(drawer.querySelector('.provider-drawer__endpoints')).toBeNull();
    expect(findByText('添加节点', 'button', drawer)).toBeUndefined();

    rows(root)[1]?.click();
    await flush();
    const nodes = drawer.querySelector('.provider-drawer__endpoints');
    expect(nodes?.textContent).toContain('gpu-1');
    expect(nodes?.textContent).toContain('http://10.0.0.8:8000/v1');
    expect(findByText('添加节点', 'button', drawer)).toBeDefined();
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('adds a Baidu credential as JSON and reloads the list', async () => {
    const aip = provider('prv_5', {
      name: '百度',
      preset_key: 'baidu-aip',
      auth_type: 'baidu_aip',
    });
    vi.mocked(listProviders).mockResolvedValue([aip]);
    vi.mocked(addCredential).mockResolvedValue(credential('c9'));
    const { root } = mount(ProvidersView, {}, MANAGER);
    await flush();
    rows(root)[0]?.click();
    await flush();

    findByText('添加凭据')?.click();
    await flush();
    const box = dialog();
    typeInto(inputNamed('api_key', box), 'ak2');
    typeInto(inputNamed('secret_key', box), 'sk2');
    await flush();
    findByText('添加', 'button', box)?.click();
    await flush();

    expect(addCredential).toHaveBeenCalledWith('prv_5', {
      label: 'primary',
      api_key: '{"api_key":"ak2","secret_key":"sk2"}',
      priority: 0,
      weight: 100,
    });
    await vi.waitFor(() => expect(listProviders).toHaveBeenCalledTimes(2));
  });

  it('adds a node to a self-hosted provider', async () => {
    vi.mocked(addEndpoint).mockResolvedValue(endpoint('e2'));
    const { root } = mount(ProvidersView, {}, MANAGER);
    await flush();
    rows(root)[1]?.click();
    await flush();

    findByText('添加节点')?.click();
    await flush();
    const box = dialog();
    typeInto(inputNamed('name', box), 'gpu-2');
    typeInto(inputNamed('base_url', box), 'http://10.0.0.9:8000/v1');
    await flush();
    findByText('添加', 'button', box)?.click();
    await flush();

    expect(addEndpoint).toHaveBeenCalledWith('prv_2', {
      name: 'gpu-2',
      base_url: 'http://10.0.0.9:8000/v1',
      max_concurrency: 16,
      weight: 100,
    });
  });
});
