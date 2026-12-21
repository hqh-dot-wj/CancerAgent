import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createKnowledgeBase, type KnowledgeBaseOut } from '@/api/knowledge';
import type { EmbeddingSpaceOut, ModelOut } from '@/api/modelHub';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import KbCreateDialog from './KbCreateDialog.vue';

vi.mock('@/api/knowledge', async (original) => ({
  ...(await original<typeof import('@/api/knowledge')>()),
  createKnowledgeBase: vi.fn(),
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

describe('KbCreateDialog', () => {
  beforeEach(() => {
    vi.mocked(createKnowledgeBase).mockReset();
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
      figure_max_per_document: 50,
    });
    expect(onCreated).toHaveBeenCalledWith(created);
    expect(props.modelValue).toBe(false);
  });

  it('shows the OCR model and the consequence only next to the external parse switch', async () => {
    open();
    await flush();
    expect(document.body.textContent).toContain('开启后，扫描页会发给所选的 OCR 服务');
    expect(document.querySelector('[aria-label="OCR 模型"]')).toBeNull();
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
