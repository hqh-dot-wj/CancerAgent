import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fetchGrants, type GrantListOut } from '@/api/grants';
import {
  listEmbeddingSpaces,
  listModels,
  listPresets,
  listModelReferences,
  listProviders,
  listRoutes,
  testModel,
} from '@/api/modelHub';
import { getUsageGroups } from '@/api/modelHubUsage';
import { findByText, flush, mount, unmountAll } from '@/testing';
import { drawer, model, provider } from '../shared/fixtures';
import ModelsView from '../ModelsView.vue';

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: vi.fn(),
  listRoutes: vi.fn(),
  listEmbeddingSpaces: vi.fn(),
  listPresets: vi.fn(),
  listProviders: vi.fn(),
  listModelReferences: vi.fn(),
  testModel: vi.fn(),
}));

vi.mock('@/api/modelHubUsage', async (original) => ({
  ...(await original<typeof import('@/api/modelHubUsage')>()),
  getUsageGroups: vi.fn(),
}));

vi.mock('@/api/grants', async (original) => ({
  ...(await original<typeof import('@/api/grants')>()),
  fetchGrants: vi.fn(),
}));

const MANAGER = { permissions: ['model.read', 'model.manage'] };
const READER = { permissions: ['model.read'] };

/** 持 model.manage 的人看到的默认授权：全员「使用」，能改能删 */
const GRANTS: GrantListOut = {
  resource: { resource_type: 'model', resource_id: 'm1', name: '通义千问 Plus' },
  owner: null,
  my_actions: ['use', 'grant'],
  grantable_levels: [2],
  can_grant_everyone: true,
  items: [
    {
      subject: { subject_type: 'everyone', subject_id: '*', name: '全员', detail: null },
      level: 2,
      granted_by: null,
      granted_at: '2026-12-01T08:00:00Z',
      editable: true,
      removable: true,
    },
  ],
};

const chat = model('m1', {
  display_name: '通义千问 Plus',
  model_name: 'qwen-plus',
  tier: 'flagship',
  capabilities: ['text', 'tool_call'],
  max_context_tokens: 131072,
  max_output_tokens: 8192,
  ttft_timeout_seconds: 20,
  total_timeout_seconds: 300,
  default_params: { temperature: 0.3 },
  pricing: {
    input_per_1m_cny: 0.8,
    output_per_1m_cny: 2,
    cached_input_per_1m_cny: 0.16,
    reasoning_per_1m_cny: null,
    unit_price_cny: 0,
    unit_scale: 1,
  },
  rate_limits: { rpm: 600 },
  long_context_upgrade_model_id: 'm2',
  vision_upgrade_model_id: 'gone',
  protocol_override: 'openai_responses',
  api_options: { endpoint_path: '/v1/responses' },
});
const long = model('m2', { display_name: '千问 Long' });
const ocr = model('m3', {
  display_name: 'PaddleOCR-VL',
  category: 'ocr_doc',
  pricing: { input_per_1m_cny: 0, output_per_1m_cny: 0, unit_price_cny: 0.05, unit_scale: 1 },
});

function rows(root: HTMLElement): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>('.el-table__body tr')];
}

function valueOf(box: HTMLElement, key: string): string {
  return box.querySelector(`.model-drawer__${key}`)?.textContent?.trim() ?? '';
}

function titlesOf(box: HTMLElement): string[] {
  return [...box.querySelectorAll('.model-drawer__title')].map(
    (title) => title.textContent?.trim() ?? '',
  );
}

function labelsOf(box: HTMLElement, group: string): string[] {
  return [...box.querySelectorAll(`.model-drawer__${group} .el-descriptions__label`)].map(
    (label) => label.textContent?.trim() ?? '',
  );
}

async function openRow(root: HTMLElement, index: number): Promise<HTMLElement> {
  rows(root)[index]?.querySelector('td')?.click();
  await flush();
  return drawer();
}

describe('ModelDrawer', () => {
  beforeEach(() => {
    vi.mocked(listModels).mockReset().mockResolvedValue([chat, long, ocr]);
    vi.mocked(listRoutes).mockReset().mockResolvedValue([]);
    vi.mocked(listEmbeddingSpaces).mockReset().mockResolvedValue([]);
    vi.mocked(listPresets).mockReset().mockResolvedValue([]);
    vi.mocked(listProviders)
      .mockReset()
      .mockResolvedValue([provider('prv_1', { name: '百炼' })]);
    vi.mocked(testModel).mockReset();
    vi.mocked(listModelReferences).mockReset().mockResolvedValue({ items: [] });
    vi.mocked(getUsageGroups).mockReset().mockResolvedValue({ group_by: 'model', items: [] });
    vi.mocked(fetchGrants).mockReset().mockResolvedValue(GRANTS);
  });

  afterEach(unmountAll);

  it('shows every field of the model read-only', async () => {
    const { root } = mount(ModelsView, {}, MANAGER);
    await flush();
    const box = await openRow(root, 0);

    expect(box.querySelector('h2')?.textContent).toBe('通义千问 Plus');
    expect(valueOf(box, 'modelName')).toBe('qwen-plus');
    expect(valueOf(box, 'category')).toBe('对话');
    expect(valueOf(box, 'provider')).toBe('百炼');
    expect(valueOf(box, 'tier')).toBe('旗舰');
    const chips = [...box.querySelectorAll('.model-drawer__chip')].map((chip) =>
      chip.textContent?.trim(),
    );
    expect(chips).toEqual(['文本', '工具调用']);
    expect(valueOf(box, 'input')).toBe('0.8');
    expect(valueOf(box, 'cachedInput')).toBe('0.16');
    expect(valueOf(box, 'reasoning')).toBe('—');
    expect(valueOf(box, 'maxContext')).toBe('131072');
    expect(valueOf(box, 'maxOutput')).toBe('8192');
    expect(valueOf(box, 'ttftTimeout')).toBe('20');
    expect(valueOf(box, 'totalTimeout')).toBe('300');
    expect(valueOf(box, 'rpm')).toBe('600');
    expect(valueOf(box, 'burst')).toBe('—');
    expect(valueOf(box, 'protocolOverride')).toBe('OpenAI Responses');
    expect(valueOf(box, 'longContextUpgrade')).toBe('千问 Long');
    expect(valueOf(box, 'visionUpgrade')).toBe('gone');
    expect(JSON.parse(valueOf(box, 'defaultParams'))).toEqual({ temperature: 0.3 });
    expect(JSON.parse(valueOf(box, 'apiOptions'))).toEqual({ endpoint_path: '/v1/responses' });
    // 只有授权面板里有输入框（改级别的下拉）
    const inputs = [...box.querySelectorAll('input, textarea')];
    expect(inputs.filter((input) => !input.closest('.model-drawer__grants'))).toEqual([]);
  });

  it('lists the prices by category and leaves out the upgrades of non-chat models', async () => {
    const { root } = mount(ModelsView, {}, MANAGER);
    await flush();
    const box = await openRow(root, 2);

    expect(labelsOf(box, 'pricing')).toEqual([
      '单价（元/页）',
      '输入（元/百万 Token）',
      '输出（元/百万 Token）',
      '计价步长（页）',
    ]);
    expect(valueOf(box, 'unit')).toBe('0.05');
    expect(labelsOf(box, 'advanced')).toEqual(['协议覆盖', '默认参数', '接口选项']);
    expect(valueOf(box, 'defaultParams')).toBe('—');
  });

  it('opens for readers too, with the provider name, and the test button does not open it', async () => {
    const { root } = mount(ModelsView, {}, READER);
    await flush();
    const box = await openRow(root, 0);
    expect(valueOf(box, 'provider')).toBe('供应商 prv_1');
    unmountAll();

    vi.mocked(testModel).mockResolvedValue({
      ok: true,
      model_id: 'm1',
      category: 'llm',
      latency_ms: 10,
      detail: '',
    });
    const manager = mount(ModelsView, {}, MANAGER);
    await flush();
    findByText('测试连通', 'button', rows(manager.root)[0])?.click();
    await flush();
    expect(testModel).toHaveBeenCalledWith('m1');
    expect(document.querySelector('.model-drawer')).toBeNull();
  });

  it('lists the grants of the model after its references and reloads them for another model', async () => {
    const { root } = mount(ModelsView, {}, MANAGER);
    await flush();
    const box = await openRow(root, 0);

    await vi.waitFor(() =>
      expect(box.querySelector('.model-drawer__grants')?.textContent).toContain('全员'),
    );
    expect(titlesOf(box)).toEqual(['引用', '授权']);
    expect(fetchGrants).toHaveBeenCalledWith(
      { resourceType: 'model', resourceId: 'm1' },
      expect.any(AbortSignal),
    );

    await openRow(root, 2);
    await vi.waitFor(() =>
      expect(fetchGrants).toHaveBeenLastCalledWith(
        { resourceType: 'model', resourceId: 'm3' },
        expect.any(AbortSignal),
      ),
    );
    expect(drawer().querySelector('h2')?.textContent).toBe('PaddleOCR-VL');
  });

  it('leaves the grants out without model.manage', async () => {
    const { root } = mount(ModelsView, {}, READER);
    await flush();
    const box = await openRow(root, 0);

    expect(box.querySelector('.model-drawer__grants')).toBeNull();
    expect(titlesOf(box)).toEqual([]);
    expect(fetchGrants).not.toHaveBeenCalled();
  });
});
