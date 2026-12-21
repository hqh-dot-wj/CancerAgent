import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { type KnowledgeBaseOut, reindexKnowledgeBase, updateKnowledgeBase } from '@/api/knowledge';
import type { ModelOut } from '@/api/modelHub';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import SettingsTab from './SettingsTab.vue';

vi.mock('@/api/knowledge', async (original) => ({
  ...(await original<typeof import('@/api/knowledge')>()),
  updateKnowledgeBase: vi.fn(),
  reindexKnowledgeBase: vi.fn(),
}));

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: async () =>
    [
      {
        id: 'see1',
        category: 'llm',
        status: 'enabled',
        capabilities: ['text', 'vision'],
        display_name: '看图',
        model_name: 'qwen-vl-max',
      },
    ] as ModelOut[],
  listRoutes: async () => [],
  listEmbeddingSpaces: async () => [],
}));

const CHUNK_POLICY = {
  paragraph_max_chars: 1500,
  chunk_min_chars: 100,
  chunk_max_chars: 600,
  overlap_sentences: 1,
};

function kb(overrides: Partial<KnowledgeBaseOut> = {}): KnowledgeBaseOut {
  return {
    id: 'kb1',
    name: '制度库',
    description: '公司制度',
    status: 'active',
    space_id: 1,
    parse_mode: 'auto',
    allow_external_parse: false,
    ocr_model_or_route: null,
    figure_mode: 'off',
    figure_model_or_route: null,
    figure_max_per_document: 50,
    rerank_model_or_route: null,
    chunk_policy: CHUNK_POLICY,
    retrieval_defaults: {
      top_n: 5,
      candidates_per_route: 50,
      rerank_candidates: 40,
      rrf_k: 60,
      vector_weight: 1,
      keyword_weight: 1,
      rerank_threshold: null,
      max_vector_distance: null,
      token_budget: 3000,
    },
    access_controlled: false,
    my_actions: ['view', 'use', 'edit'],
    ...overrides,
  } as KnowledgeBaseOut;
}

function input(name: string): HTMLInputElement {
  return document.querySelector<HTMLInputElement>(`[name="${name}"]`) as HTMLInputElement;
}

function saveButton(): HTMLButtonElement | undefined {
  return findByText('保存') as HTMLButtonElement | undefined;
}

function open(current = kb()) {
  const onChanged = vi.fn();
  const mounted = mount(SettingsTab, { kb: current, onChanged }, { permissions: ['model.read'] });
  return { ...mounted, onChanged };
}

async function toggle(name: string): Promise<void> {
  input(name).closest<HTMLElement>('.el-switch')?.click();
  await flush();
}

function rejectWith(code: string, title: string): void {
  vi.mocked(updateKnowledgeBase).mockRejectedValue(
    new ProblemDetailError({ type: 'about:blank', title, status: 400, code }),
  );
}

const WITH_FIGURES = { allow_external_parse: true, figure_mode: 'describe' } as const;

async function confirmBox(): Promise<string> {
  const box = await vi.waitFor(() => {
    const found = document.querySelector('.el-message-box');
    expect(found).not.toBeNull();
    return found as HTMLElement;
  });
  const text = box.querySelector('.el-message-box__message')?.textContent ?? '';
  [...box.querySelectorAll<HTMLButtonElement>('.el-message-box__btns button')].at(-1)?.click();
  return text;
}

describe('SettingsTab', () => {
  beforeEach(() => {
    vi.mocked(updateKnowledgeBase).mockImplementation(
      async (_id, body) =>
        ({
          ...kb(),
          ...body,
        }) as KnowledgeBaseOut,
    );
    vi.mocked(reindexKnowledgeBase).mockResolvedValue({ queued: 4 });
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('saves only the fields that changed', async () => {
    const { onChanged } = open();
    await flush();
    expect(saveButton()?.disabled).toBe(true);

    typeInto(input('name'), '制度与流程');
    await flush();
    saveButton()?.click();
    await flush();

    expect(updateKnowledgeBase).toHaveBeenCalledWith('kb1', { name: '制度与流程' });
    expect(onChanged).toHaveBeenCalledTimes(1);
    expect(findByText('全部重建')).toBeUndefined();
  });

  it('offers a confirmed full rebuild after the chunk policy is saved', async () => {
    const { onChanged } = open();
    await flush();
    typeInto(input('chunk_max_chars'), '800');
    await flush();
    saveButton()?.click();
    await flush();

    expect(updateKnowledgeBase).toHaveBeenCalledWith('kb1', {
      chunk_policy: { ...CHUNK_POLICY, chunk_max_chars: 800 },
    });
    findByText('全部重建')?.click();
    expect(await confirmBox()).toBe('会重新分块和向量化所有文档，期间检索结果可能变化。');
    await vi.waitFor(() => expect(reindexKnowledgeBase).toHaveBeenCalledWith('kb1', false));
    await vi.waitFor(() => expect(findByText('全部重建')).toBeUndefined());
    expect(onChanged).toHaveBeenCalledTimes(2);
  });

  it('bounds chunk sizes by each other', async () => {
    open();
    await flush();
    expect(input('chunk_min_chars').getAttribute('aria-valuemax')).toBe('599');
    expect(input('chunk_max_chars').getAttribute('aria-valuemin')).toBe('101');
    expect(input('chunk_max_chars').getAttribute('aria-valuemax')).toBe('1500');
    expect(input('paragraph_max_chars').getAttribute('aria-valuemin')).toBe('600');
  });

  it('keeps unsaved edits when the knowledge base is refreshed, follows it otherwise', async () => {
    const { props } = open();
    await flush();
    props.kb = kb({ description: '别处改过' });
    await flush();
    expect(input('description').value).toBe('别处改过');

    typeInto(input('name'), '新名字');
    props.kb = kb({ description: '又改过', document_count: 9 });
    await flush();
    expect(input('name').value).toBe('新名字');
    expect(input('description').value).toBe('别处改过');
  });

  it('offers image understanding only with external parsing, and saves its changes', async () => {
    open(kb({ allow_external_parse: true }));
    await flush();
    await toggle('figure_mode');
    document
      .querySelector<HTMLElement>('[aria-label="视觉模型"]')
      ?.closest<HTMLElement>('.el-select__wrapper')
      ?.click();
    await flush();
    findByText('看图 · qwen-vl-max', '.el-select-dropdown__item')?.click();
    typeInto(input('figure_max_per_document'), '80');
    await flush();
    saveButton()?.click();
    await flush();

    expect(updateKnowledgeBase).toHaveBeenCalledWith('kb1', {
      figure_mode: 'describe',
      figure_model_or_route: 'see1',
      figure_max_per_document: 80,
    });
  });

  it('turns image understanding off together with external parsing', async () => {
    open(kb({ ...WITH_FIGURES, figure_model_or_route: 'see1' }));
    await flush();
    await toggle('allow_external_parse');
    expect(document.querySelector('[name="figure_mode"]')).toBeNull();
    saveButton()?.click();
    await flush();

    expect(updateKnowledgeBase).toHaveBeenCalledWith('kb1', {
      allow_external_parse: false,
      figure_mode: 'off',
    });
  });

  it('puts a vision model rejection under the vision model, other rejections in a message', async () => {
    rejectWith('FIGURE_MODEL_NOT_VISION', '图片理解模型不能识别图片');
    open(kb({ ...WITH_FIGURES }));
    await flush();
    typeInto(input('figure_max_per_document'), '60');
    await flush();
    saveButton()?.click();
    const item = document.querySelector('[aria-label="视觉模型"]')?.closest('.el-form-item');
    await vi.waitFor(() =>
      expect(item?.querySelector('.el-form-item__error')?.textContent?.trim()).toBe(
        '所选模型不能识别图片',
      ),
    );

    rejectWith('FIGURE_REQUIRES_EXTERNAL_PARSE', '开启图片理解需要允许外发解析');
    saveButton()?.click();
    await vi.waitFor(() =>
      expect(document.querySelector('.el-message')?.textContent).toContain(
        '开启图片理解需要允许外发解析',
      ),
    );
    await vi.waitFor(() => expect(item?.querySelector('.el-form-item__error')).toBeNull());
  });

  it('is read-only while the knowledge base is being deleted', async () => {
    open(kb({ status: 'deleting', my_actions: ['view', 'use', 'edit', 'delete'] }));
    await flush();
    expect(input('name').disabled).toBe(true);
    expect(input('chunk_max_chars').disabled).toBe(true);
    expect(saveButton()).toBeUndefined();
  });
});
