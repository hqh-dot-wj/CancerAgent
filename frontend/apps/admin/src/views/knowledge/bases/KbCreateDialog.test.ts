import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createKnowledgeBase, getModelDefaults, type KnowledgeBaseOut } from '@/api/knowledge';
import type { EmbeddingSpaceOut, ModelOut } from '@/api/modelHub';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import KbCreateDialog from './KbCreateDialog.vue';

vi.mock('@/api/knowledge', async (original) => ({
  ...(await original<typeof import('@/api/knowledge')>()),
  createKnowledgeBase: vi.fn(),
  getModelDefaults: vi.fn(),
}));

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: async () =>
    [
      {
        id: 'ocr1',
        category: 'ocr_doc',
        status: 'enabled',
        display_name: '文档 OCR',
        model_name: 'vl',
      },
      {
        id: 'see1',
        category: 'llm',
        status: 'enabled',
        capabilities: ['text', 'vision'],
        display_name: '看图',
        model_name: 'qwen-vl-max',
      },
      {
        id: 'chat1',
        category: 'llm',
        status: 'enabled',
        capabilities: ['text'],
        display_name: '对话',
        model_name: 'qwen-max',
      },
    ] as ModelOut[],
  listRoutes: async () => [],
  listEmbeddingSpaces: async () =>
    [{ id: 3, name: '通用向量', dims: 1024, vector_type: 'vector' }] as EmbeddingSpaceOut[],
}));

const CREATOR = { permissions: ['knowledge.create', 'model.read'] };
const INVISIBLE = '不能包含不可见字符或控制字符';
const created = { id: 'kb-new', name: '制度库' } as KnowledgeBaseOut;

function field(name: string): HTMLInputElement {
  return document.querySelector<HTMLInputElement>(`[name="${name}"]`) as HTMLInputElement;
}

function errorUnder(name: string): string {
  const item = field(name).closest('.el-form-item');
  return item?.querySelector('.el-form-item__error')?.textContent?.trim() ?? '';
}

/** 点开下拉，选文字相同的那一项 */
async function choose(selectLabel: string, optionText: string): Promise<void> {
  document
    .querySelector<HTMLElement>(`[aria-label="${selectLabel}"]`)
    ?.closest<HTMLElement>('.el-select__wrapper')
    ?.click();
  await flush();
  [...document.querySelectorAll<HTMLElement>('.el-select-dropdown__item')]
    .find((item) => item.textContent?.trim() === optionText)
    ?.click();
  await flush();
}

function open() {
  const onCreated = vi.fn();
  const mounted = mount(
    KbCreateDialog,
    {
      modelValue: true,
      onCreated,
      'onUpdate:modelValue': (value: boolean) => {
        mounted.props.modelValue = value;
      },
    },
    CREATOR,
  );
  return { ...mounted, onCreated };
}

function submitButton(): HTMLButtonElement | undefined {
  return findByText('新建知识库') as HTMLButtonElement | undefined;
}

async function toggle(name: string): Promise<void> {
  field(name).closest<HTMLElement>('.el-switch')?.click();
  await flush();
}

/** 填好名称和空间，打开外发解析和图片理解 */
async function fillWithFigures(): Promise<void> {
  typeInto(field('name'), '制度库');
  await choose('向量空间', '通用向量 · 1024 · vector');
  await toggle('allow_external_parse');
  await toggle('figure_mode');
}

function placeholderOf(label: string): string {
  return (
    document
      .querySelector(`[aria-label="${label}"]`)
      ?.closest('.el-select__wrapper')
      ?.querySelector('.el-select__placeholder')
      ?.textContent?.trim() ?? ''
  );
}

function payload(): unknown {
  return vi.mocked(createKnowledgeBase).mock.calls[0]?.[0];
}

describe('KbCreateDialog', () => {
  beforeEach(() => {
    vi.mocked(createKnowledgeBase).mockReset();
    vi.mocked(getModelDefaults).mockResolvedValue({ ocr: true, rerank: true, figure: true });
  });

  afterEach(unmountAll);

  it('needs a name and a space, then creates with the chosen options', async () => {
    vi.mocked(createKnowledgeBase).mockResolvedValue(created);
    const { onCreated, props } = open();
    await flush();
    expect(submitButton()?.disabled).toBe(true);

    typeInto(field('name'), ' 制度库 ');
    await choose('向量空间', '通用向量 · 1024 · vector');
    expect(submitButton()?.disabled).toBe(false);
    document
      .querySelector<HTMLElement>('[name="allow_external_parse"]')
      ?.closest<HTMLElement>('.el-switch')
      ?.click();
    await flush();
    await choose('OCR 模型', '文档 OCR · vl');
    submitButton()?.click();
    await flush();

    expect(createKnowledgeBase).toHaveBeenCalledWith({
      name: '制度库',
      description: null,
      space_id: 3,
      parse_mode: 'auto',
      allow_external_parse: true,
      ocr_model_or_route: 'ocr1',
      rerank_model_or_route: null,
      access_controlled: false,
      figure_mode: 'off',
      figure_model_or_route: null,
      figure_max_per_document: 50,
    });
    expect(onCreated).toHaveBeenCalledWith(created);
    expect(props.modelValue).toBe(false);
  });

  it('says 未配置 for models the platform has no default for', async () => {
    vi.mocked(getModelDefaults).mockResolvedValue({ ocr: false, rerank: false, figure: true });
    open();
    await flush();
    await toggle('allow_external_parse');
    await toggle('figure_mode');
    expect(placeholderOf('OCR 模型')).toBe('未配置');
    expect(placeholderOf('重排模型')).toBe('未配置');
    expect(placeholderOf('视觉模型')).toBe('默认');
  });

  it('shows the OCR model and the consequence only next to the external parse switch', async () => {
    open();
    await flush();
    expect(document.body.textContent).toContain('开启后，扫描页会发给所选的 OCR 服务');
    expect(document.querySelector('[aria-label="OCR 模型"]')).toBeNull();
    expect(document.querySelector('[name="figure_mode"]')).toBeNull();
  });

  it('creates with image understanding, offering only models that can read images', async () => {
    vi.mocked(createKnowledgeBase).mockResolvedValue(created);
    open();
    await flush();
    await fillWithFigures();
    expect(document.body.textContent).toContain(
      '开启后，文档里的图片会发给外部视觉模型识别，产生费用',
    );
    document
      .querySelector<HTMLElement>('[aria-label="视觉模型"]')
      ?.closest<HTMLElement>('.el-select__wrapper')
      ?.click();
    await flush();
    const options = [...document.querySelectorAll('.el-select-dropdown__item')].map((item) =>
      item.textContent?.trim(),
    );
    expect(options).toContain('看图 · qwen-vl-max');
    expect(options).not.toContain('对话 · qwen-max');
    await choose('视觉模型', '看图 · qwen-vl-max');
    typeInto(field('figure_max_per_document'), '80');
    await flush();
    submitButton()?.click();
    await flush();

    expect(payload()).toMatchObject({
      allow_external_parse: true,
      figure_mode: 'describe',
      figure_model_or_route: 'see1',
      figure_max_per_document: 80,
    });
  });

  it('turns image understanding off when external parsing is turned off', async () => {
    vi.mocked(createKnowledgeBase).mockResolvedValue(created);
    open();
    await flush();
    await fillWithFigures();
    await toggle('allow_external_parse');
    expect(document.querySelector('[name="figure_mode"]')).toBeNull();
    submitButton()?.click();
    await flush();

    expect(payload()).toMatchObject({
      allow_external_parse: false,
      figure_mode: 'off',
      figure_model_or_route: null,
    });
  });

  it('puts a vision model rejection under the vision model', async () => {
    vi.mocked(createKnowledgeBase).mockRejectedValue(
      new ProblemDetailError({
        type: 'about:blank',
        title: '开启图片理解需要选择视觉模型',
        status: 400,
        code: 'FIGURE_MODEL_REQUIRED',
      }),
    );
    open();
    await flush();
    await fillWithFigures();
    submitButton()?.click();
    await flush();
    const item = document.querySelector('[aria-label="视觉模型"]')?.closest('.el-form-item');
    await vi.waitFor(() =>
      expect(item?.querySelector('.el-form-item__error')?.textContent?.trim()).toBe(
        '没有配置默认视觉模型，需要选择一个',
      ),
    );
  });

  it('checks the name before creating', async () => {
    open();
    await flush();
    typeInto(field('name'), '制度\u200b库');
    await choose('向量空间', '通用向量 · 1024 · vector');
    submitButton()?.click();
    await vi.waitFor(() => expect(errorUnder('name')).toBe(INVISIBLE));
    expect(createKnowledgeBase).not.toHaveBeenCalled();
  });

  it('puts a missing space under the space field', async () => {
    vi.mocked(createKnowledgeBase).mockRejectedValue(
      new ProblemDetailError({
        type: 'about:blank',
        title: '向量空间不存在',
        status: 400,
        code: 'EMBEDDING_SPACE_NOT_FOUND',
      }),
    );
    open();
    await flush();
    typeInto(field('name'), '制度库');
    await choose('向量空间', '通用向量 · 1024 · vector');
    submitButton()?.click();
    await flush();
    const spaceItem = document.querySelector('[aria-label="向量空间"]')?.closest('.el-form-item');
    await vi.waitFor(() =>
      expect(spaceItem?.querySelector('.el-form-item__error')?.textContent?.trim()).toBe(
        '向量空间不存在',
      ),
    );
  });
});
