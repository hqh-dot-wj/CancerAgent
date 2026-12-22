import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  createModel,
  listEmbeddingSpaces,
  listModels,
  listPresets,
  listProviders,
  listRoutes,
  testModel,
} from '@/api/modelHub';
import { getUsageGroups } from '@/api/modelHubUsage';
import { findByText, flush, mount, probeTableColumns, typeInto, unmountAll } from '@/testing';
import {
  dialog,
  inputNamed,
  messageTexts,
  model,
  optionTexts,
  pickOption,
  preset,
  provider,
  template,
} from '../shared/fixtures';
import ModelsView from '../ModelsView.vue';

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: vi.fn(),
  listRoutes: vi.fn(),
  listEmbeddingSpaces: vi.fn(),
  listPresets: vi.fn(),
  listProviders: vi.fn(),
  createModel: vi.fn(),
  testModel: vi.fn(),
}));

vi.mock('@/api/modelHubUsage', async (original) => ({
  ...(await original<typeof import('@/api/modelHubUsage')>()),
  getUsageGroups: vi.fn(),
}));

const MANAGER = { permissions: ['model.read', 'model.manage'] };
const READER = { permissions: ['model.read'] };

const chat = model('m1', { display_name: '通义千问 Plus', provider_id: 'prv_1' });
const ocr = model('m2', {
  display_name: 'PaddleOCR-VL',
  category: 'ocr_doc',
  provider_id: 'prv_2',
  status: 'disabled',
});
const paddle = template('paddle-vl-parser', {
  display_name: 'PaddleOCR-VL 1.8',
  category: 'ocr_doc',
  capabilities: ['pdf_in', 'vision'],
});
const baidu = preset('baidu-aip', { recommended_models: [paddle] });

function rows(root: HTMLElement): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>('.el-table__body tr')];
}

async function openCreate(): Promise<HTMLElement> {
  findByText('新建模型')?.click();
  await flush();
  return dialog();
}

describe('ModelsView', () => {
  beforeEach(() => {
    vi.mocked(listModels).mockReset().mockResolvedValue([chat, ocr]);
    vi.mocked(listRoutes).mockReset().mockResolvedValue([]);
    vi.mocked(listEmbeddingSpaces).mockReset().mockResolvedValue([]);
    vi.mocked(listPresets).mockReset().mockResolvedValue([baidu]);
    vi.mocked(listProviders)
      .mockReset()
      .mockResolvedValue([
        provider('prv_1', { name: '百炼' }),
        provider('prv_2', { name: '百度', preset_key: 'baidu-aip' }),
      ]);
    vi.mocked(createModel).mockReset();
    vi.mocked(testModel).mockReset();
    vi.mocked(getUsageGroups).mockReset().mockResolvedValue({ group_by: 'model', items: [] });
  });

  afterEach(unmountAll);

  it('shows models by display name, category, provider name and status', async () => {
    const { root } = mount(ModelsView, {}, MANAGER);
    await flush();

    expect(root.querySelector('h1')?.textContent).toBe('模型');
    const [first, second] = rows(root);
    expect(first?.textContent).toContain('通义千问 Plus');
    expect(first?.textContent).toContain('m-m1');
    expect(first?.textContent).toContain('对话');
    expect(first?.textContent).toContain('百炼');
    expect(second?.textContent).toContain('文档解析');
    expect(second?.textContent).toContain('已停用');
    expect(findByText('测试连通', 'button', first)).toBeDefined();
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('hides creating and testing without model.manage and still shows provider names', async () => {
    const { root } = mount(ModelsView, {}, READER);
    await flush();

    expect(listProviders).not.toHaveBeenCalled();
    expect(listPresets).not.toHaveBeenCalled();
    expect(findByText('新建模型')).toBeUndefined();
    expect(findByText('测试连通')).toBeUndefined();
    expect(rows(root)[0]?.textContent).toContain('供应商 prv_1');
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('filters by category and provider with placeholders instead of labels', async () => {
    const { root } = mount(ModelsView, {}, MANAGER);
    await flush();
    const category = root.querySelector('.models-view__category');
    const owner = root.querySelector('.models-view__provider');
    expect(category?.textContent).toContain('类别');
    expect(owner?.textContent).toContain('供应商');
    expect(optionTexts(owner)).toEqual(['百炼', '百度']);

    await pickOption(category, '文档解析');
    expect(rows(root).map((row) => row.textContent)).toEqual([
      expect.stringContaining('PaddleOCR-VL'),
    ]);
    await pickOption(owner, '百炼');
    expect(root.textContent).toContain('暂无模型');
  });

  it('reports the latency of a successful connectivity test', async () => {
    vi.mocked(testModel).mockResolvedValue({
      ok: true,
      model_id: 'm1',
      category: 'llm',
      latency_ms: 312.6,
      detail: '对话探针响应正常',
    });
    const { root } = mount(ModelsView, {}, MANAGER);
    await flush();

    findByText('测试连通', 'button', rows(root)[0])?.click();
    await flush();

    expect(testModel).toHaveBeenCalledWith('m1');
    await vi.waitFor(() => expect(messageTexts()).toContain('连通正常，耗时 313 ms'));
  });

  it('shows the detail of a failed connectivity test', async () => {
    vi.mocked(testModel).mockResolvedValue({
      ok: false,
      model_id: 'm1',
      category: 'llm',
      latency_ms: 20,
      detail: '[MODEL_CREDENTIAL_INVALID] 密钥无效',
    });
    const { root } = mount(ModelsView, {}, MANAGER);
    await flush();

    findByText('测试连通', 'button', rows(root)[0])?.click();
    await vi.waitFor(() => expect(messageTexts()).toContain('[MODEL_CREDENTIAL_INVALID] 密钥无效'));
  });

  it('creates a model from a recommended template and reloads the list', async () => {
    vi.mocked(createModel).mockResolvedValue(model('m3'));
    mount(ModelsView, {}, MANAGER);
    await flush();
    const box = await openCreate();
    expect(box.querySelector('.model-form__template')).toBeNull();

    await pickOption(box.querySelector('.model-form__provider'), '百度');
    await pickOption(
      box.querySelector('.model-form__template'),
      'PaddleOCR-VL 1.8 · paddle-vl-parser',
    );
    expect(inputNamed('model_name', box).value).toBe('paddle-vl-parser');
    expect(inputNamed('display_name', box).value).toBe('PaddleOCR-VL 1.8');
    expect(box.querySelector('.model-form__category')?.textContent).toContain('文档解析');
    findByText('新建', 'button', box)?.click();
    await flush();

    expect(createModel).toHaveBeenCalledWith(
      expect.objectContaining({
        provider_id: 'prv_2',
        category: 'ocr_doc',
        model_name: 'paddle-vl-parser',
        display_name: 'PaddleOCR-VL 1.8',
        capabilities: ['pdf_in', 'vision'],
        max_context_tokens: 32768,
        api_options: {},
      }),
    );
    await vi.waitFor(() => expect(listModels).toHaveBeenCalledTimes(2));
  });

  it('keeps capabilities outside the advanced section so a typed-in model can be given vision', async () => {
    vi.mocked(createModel).mockResolvedValue(model('m3'));
    mount(ModelsView, {}, MANAGER);
    await flush();
    const box = await openCreate();
    await pickOption(box.querySelector('.model-form__provider'), '百炼');
    await pickOption(box.querySelector('.model-form__category'), '对话');
    typeInto(inputNamed('model_name', box), 'qwen3.7-plus');
    typeInto(inputNamed('display_name', box), '千问 3.7 Plus');

    const capabilities = box.querySelector('.model-form__capabilities');
    expect(capabilities?.closest('.el-collapse')).toBeNull();
    await pickOption(capabilities, '视觉');
    findByText('新建', 'button', box)?.click();
    await flush();

    expect(createModel).toHaveBeenCalledWith(
      expect.objectContaining({ model_name: 'qwen3.7-plus', capabilities: ['vision'] }),
    );
  });

  it('checks that api_options parses before submitting', async () => {
    vi.mocked(createModel).mockResolvedValue(model('m3'));
    mount(ModelsView, {}, MANAGER);
    await flush();
    const box = await openCreate();
    await pickOption(box.querySelector('.model-form__provider'), '百炼');
    await pickOption(box.querySelector('.model-form__category'), '对话');
    typeInto(inputNamed('model_name', box), 'gpt-x');
    typeInto(inputNamed('display_name', box), 'GPT X');
    typeInto(inputNamed('api_options', box), '{"api_version": ');
    await flush();
    findByText('新建', 'button', box)?.click();
    await vi.waitFor(() => expect(box.textContent).toContain('不是有效的 JSON'));

    typeInto(inputNamed('api_options', box), '["x"]');
    await flush();
    findByText('新建', 'button', box)?.click();
    await vi.waitFor(() => expect(box.textContent).toContain('要是 JSON 对象'));
    expect(createModel).not.toHaveBeenCalled();

    typeInto(inputNamed('api_options', box), '{"api_version": "2024-10-21"}');
    await flush();
    findByText('新建', 'button', box)?.click();
    await flush();
    expect(createModel).toHaveBeenCalledWith(
      expect.objectContaining({ api_options: { api_version: '2024-10-21' } }),
    );
  });
});
