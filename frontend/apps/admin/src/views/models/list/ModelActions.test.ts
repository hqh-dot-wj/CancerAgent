import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fetchGrants, type GrantListOut } from '@/api/grants';
import {
  deleteModel,
  listEmbeddingSpaces,
  listModelReferences,
  listModels,
  listPresets,
  listProviders,
  listRoutes,
  setModelEnabled,
  testModel,
} from '@/api/modelHub';
import { getUsageGroups, type UsageGroupRowOut } from '@/api/modelHubUsage';
import { flush, mount, probeTableColumns, unmountAll } from '@/testing';
import {
  confirmBox,
  confirmMessage,
  confirmOk,
  confirmReferences,
  drawer,
  messageTexts,
  model,
  provider,
  reference,
  referenceRows,
  rowButton,
} from '../shared/fixtures';
import ModelsView from '../ModelsView.vue';

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: vi.fn(),
  listRoutes: vi.fn(),
  listEmbeddingSpaces: vi.fn(),
  listPresets: vi.fn(),
  listProviders: vi.fn(),
  testModel: vi.fn(),
  setModelEnabled: vi.fn(),
  deleteModel: vi.fn(),
  listModelReferences: vi.fn(),
}));

vi.mock('@/api/modelHubUsage', async (original) => ({
  ...(await original<typeof import('@/api/modelHubUsage')>()),
  getUsageGroups: vi.fn(),
}));

// 有 model.manage 时详情抽屉里有授权面板，断言见 ModelDrawer.test.ts
vi.mock('@/api/grants', async (original) => ({
  ...(await original<typeof import('@/api/grants')>()),
  fetchGrants: vi.fn(),
}));

const MANAGER = { permissions: ['model.read', 'model.manage'] };
const READER = { permissions: ['model.read'] };
const DAY_MS = 86_400_000;
const WEEK_DAYS = 7;
const TOLERANCE_MS = 60_000;

const NO_GRANTS: GrantListOut = {
  resource: { resource_type: 'model', resource_id: 'm1' },
  owner: null,
  my_actions: ['use', 'grant'],
  grantable_levels: [2],
  can_grant_everyone: true,
  items: [],
};

const chat = model('m1', { display_name: '千问 Plus' });
const ocr = model('m2', { display_name: 'PaddleOCR', category: 'ocr_doc', status: 'disabled' });
const idle = model('m3', { display_name: '闲置' });

function usageRow(key: string | null, calls: number, cost: number): UsageGroupRowOut {
  return {
    key,
    calls,
    cost_cny: cost,
    failed_calls: 0,
    input_tokens: 0,
    output_tokens: 0,
    cached_input_tokens: 0,
    reasoning_tokens: 0,
    estimated_calls: 0,
  };
}

function rows(root: HTMLElement): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>('.el-table__body tr')];
}

function usageCells(root: HTMLElement): string[][] {
  return rows(root).map((row) => [
    row.querySelector('.models-view__calls')?.textContent?.trim() ?? '',
    row.querySelector('.models-view__cost')?.textContent?.trim() ?? '',
  ]);
}

describe('ModelsView row actions', () => {
  beforeEach(() => {
    vi.mocked(listModels).mockReset().mockResolvedValue([chat, ocr, idle]);
    vi.mocked(listRoutes).mockReset().mockResolvedValue([]);
    vi.mocked(listEmbeddingSpaces).mockReset().mockResolvedValue([]);
    vi.mocked(listPresets).mockReset().mockResolvedValue([]);
    vi.mocked(listProviders)
      .mockReset()
      .mockResolvedValue([provider('prv_1', { name: '百炼' })]);
    vi.mocked(testModel).mockReset();
    vi.mocked(setModelEnabled).mockReset().mockResolvedValue(chat);
    vi.mocked(deleteModel).mockReset().mockResolvedValue(undefined);
    vi.mocked(listModelReferences).mockReset().mockResolvedValue({ items: [] });
    vi.mocked(getUsageGroups)
      .mockReset()
      .mockResolvedValue({
        group_by: 'model',
        items: [usageRow('m1', 12, 0.123456), usageRow('m2', 3, 0), usageRow(null, 1, 1)],
      });
    vi.mocked(fetchGrants).mockReset().mockResolvedValue(NO_GRANTS);
  });

  afterEach(unmountAll);

  it('merges one 7-day usage request into the calls and cost columns by model id', async () => {
    const { root } = mount(ModelsView, {}, READER);
    await flush();

    expect(getUsageGroups).toHaveBeenCalledTimes(1);
    const [query] = vi.mocked(getUsageGroups).mock.calls[0] ?? [];
    expect(query).toMatchObject({ group_by: 'model' });
    const since = Date.parse(query?.since ?? '');
    expect(Math.abs(Date.now() - WEEK_DAYS * DAY_MS - since)).toBeLessThan(TOLERANCE_MS);
    expect(usageCells(root)).toEqual([
      ['12', '0.1235'],
      ['3', '0'],
      ['0', '0'],
    ]);
    const headers = [...root.querySelectorAll('.el-table__header th')].map((th) =>
      th.textContent?.trim(),
    );
    expect(headers).toEqual(expect.arrayContaining(['近 7 天调用', '近 7 天费用（元）']));
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('shows a dash for models that fell into the merged others', async () => {
    vi.mocked(getUsageGroups).mockResolvedValue({
      group_by: 'model',
      items: [usageRow('m1', 12, 2)],
      others: { ...usageRow(null, 9, 1), p95_latency_ms: null },
    });
    const { root } = mount(ModelsView, {}, READER);
    await flush();

    expect(usageCells(root)).toEqual([
      ['12', '2'],
      ['—', '—'],
      ['—', '—'],
    ]);
  });

  it('renders no row actions without model.manage', async () => {
    const { root } = mount(ModelsView, {}, READER);
    await flush();

    for (const text of ['编辑', '停用', '启用', '删除', '测试连通']) {
      expect(rowButton(rows(root)[0], text), text).toBeUndefined();
    }
    expect(listModelReferences).not.toHaveBeenCalled();
  });

  it('offers enable for disabled models and enables them without a confirmation', async () => {
    const { root } = mount(ModelsView, {}, MANAGER);
    await flush();
    const [first, second] = rows(root);
    expect(rowButton(first, '停用')).toBeDefined();
    expect(rowButton(second, '启用')).toBeDefined();

    rowButton(second, '启用')?.click();
    await flush();

    expect(setModelEnabled).toHaveBeenCalledWith('m2', true);
    await vi.waitFor(() => expect(messageTexts()).toContain('已启用'));
    expect(listModels).toHaveBeenCalledTimes(2);
  });

  it('lists who uses a model before disabling it', async () => {
    vi.mocked(listModelReferences).mockResolvedValue({
      items: [
        reference('knowledge_base', 'kb1', { label: '产品手册', field: 'ocr_model_or_route' }),
        reference('knowledge_base', 'kb1', { label: '产品手册', field: 'figure_model_or_route' }),
        reference('route', 'r1', { label: '@chat', field: 'fallback_model_ids' }),
      ],
    });
    const { root } = mount(ModelsView, {}, MANAGER);
    await flush();

    rowButton(rows(root)[0], '停用')?.click();
    const box = await confirmBox();

    expect(listModelReferences).toHaveBeenCalledWith('m1', expect.any(AbortSignal));
    expect(box.querySelector('.el-dialog__title')?.textContent).toBe('停用「千问 Plus」');
    expect(confirmMessage(box)).toBe(
      '1 个知识库、1 条路由在用。停用后路由会跳过它，直接选用它的知识库调用会失败。',
    );
    expect(confirmReferences(box)).toHaveLength(3);
    confirmOk(box)?.click();
    await flush();

    expect(setModelEnabled).toHaveBeenCalledWith('m1', false);
    await vi.waitFor(() => expect(messageTexts()).toContain('已停用'));
  });

  it('refuses to delete a referenced model and deletes an unreferenced one', async () => {
    vi.mocked(listModelReferences).mockResolvedValueOnce({
      items: [reference('embedding_space', '3', { label: '通用', field: 'model_id' })],
    });
    const { root } = mount(ModelsView, {}, MANAGER);
    await flush();

    rowButton(rows(root)[0], '删除')?.click();
    let box = await confirmBox();
    expect(confirmMessage(box)).toBe('1 个向量空间在用，不能删除。');
    expect(confirmReferences(box)).toEqual(['向量空间 通用 向量模型']);
    expect(confirmOk(box)).toBeNull();
    box.querySelector<HTMLButtonElement>('.el-dialog__footer button')?.click();
    await flush();

    rowButton(rows(root)[2], '删除')?.click();
    box = await confirmBox();
    expect(confirmMessage(box)).toBe('删除后不能恢复。');
    confirmOk(box)?.click();
    await flush();
    expect(deleteModel).toHaveBeenCalledWith('m3');
    await vi.waitFor(() => expect(messageTexts()).toContain('已删除'));
  });

  it('shows the 7-day usage, the last test and the references in the drawer', async () => {
    vi.mocked(testModel).mockResolvedValue({
      ok: false,
      model_id: 'm1',
      category: 'llm',
      latency_ms: 20,
      detail: '密钥无效',
    });
    vi.mocked(listModelReferences).mockResolvedValue({
      items: [reference('route', 'r1', { label: '@chat', field: 'primary_model_id' })],
    });
    const { root } = mount(ModelsView, {}, MANAGER);
    await flush();
    rowButton(rows(root)[0], '测试连通')?.click();
    await flush();

    rows(root)[0]?.click();
    await flush();
    const box = drawer();
    expect(box.querySelector('.model-activity__calls')?.textContent).toBe('12');
    expect(box.querySelector('.model-activity__cost')?.textContent).toBe('0.1235');
    expect(box.querySelector('.model-activity__test')?.textContent).toContain('失败');
    expect(box.querySelector('.model-activity__test')?.textContent).toContain('密钥无效');
    await vi.waitFor(() =>
      expect(referenceRows(box.querySelector('.model-drawer__references') ?? box)).toEqual([
        '路由 @chat 主模型',
      ]),
    );
  });

  it('keeps references out of the drawer without model.manage', async () => {
    const { root } = mount(ModelsView, {}, READER);
    await flush();
    rows(root)[0]?.click();
    await flush();

    expect(drawer().querySelector('.model-drawer__references')).toBeNull();
    expect(drawer().querySelector('.model-activity__test')).toBeNull();
    expect(listModelReferences).not.toHaveBeenCalled();
  });
});
