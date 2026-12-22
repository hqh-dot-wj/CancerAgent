import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  batchCreateEvalCases,
  type EvalCaseOut,
  type SynthesizedCaseOut,
  synthesizeEvalCases,
} from '@/api/knowledgeRetrieval';
import type { ModelOut } from '@/api/modelHub';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import EvalSynthesizeDialog from './EvalSynthesizeDialog.vue';

vi.mock('@/api/knowledgeRetrieval', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeRetrieval')>()),
  synthesizeEvalCases: vi.fn(),
  batchCreateEvalCases: vi.fn(),
}));

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: async () =>
    [
      { id: 'm1', category: 'llm', status: 'enabled', display_name: '名m1', model_name: 'm1' },
    ] as ModelOut[],
  listRoutes: async () => [],
  listEmbeddingSpaces: async () => [],
}));

function candidate(n: number): SynthesizedCaseOut {
  return {
    question: `问题${n}`,
    expected_paragraph_id: `p${n}`,
    document_id: 'd1',
    document_name: '报销规范.pdf',
    title_path: ['第三章'],
    snippet: `段落${n}摘要`,
  };
}

function open(remainingQuota = 50) {
  const onSaved = vi.fn();
  mount(
    EvalSynthesizeDialog,
    { kbId: 'kb1', remainingQuota, modelValue: true, onSaved },
    { permissions: ['model.read'] },
  );
  return onSaved;
}

async function pickModel(): Promise<void> {
  document.querySelector<HTMLElement>('.el-dialog .el-select__wrapper')?.click();
  await flush();
  findByText('名m1 · m1', '.el-select-dropdown__item')?.click();
  await flush();
}

function generateButton(): HTMLButtonElement {
  return findByText('生成候选题') as HTMLButtonElement;
}

function countInput(): HTMLInputElement {
  return document.querySelector<HTMLInputElement>(
    'input[name="synthesize_count"]',
  ) as HTMLInputElement;
}

describe('EvalSynthesizeDialog', () => {
  beforeEach(() => {
    vi.mocked(synthesizeEvalCases)
      .mockReset()
      .mockResolvedValue({ candidates: [candidate(1), candidate(2), candidate(3)] });
    vi.mocked(batchCreateEvalCases)
      .mockReset()
      .mockResolvedValue([{ id: 'case1' }] as EvalCaseOut[]);
  });

  afterEach(unmountAll);

  it('needs a chat model before generating and caps the sample count at 30', async () => {
    open();
    await flush();
    expect(generateButton().disabled).toBe(true);
    expect(countInput().getAttribute('aria-valuemax')).toBe('30');
    await pickModel();
    expect(generateButton().disabled).toBe(false);
  });

  it('never asks for more cases than the set has room for', async () => {
    open(2);
    await flush();
    expect(countInput().getAttribute('aria-valuemax')).toBe('2');
    await pickModel();
    generateButton().click();
    await vi.waitFor(() =>
      expect(synthesizeEvalCases).toHaveBeenCalledWith('kb1', { count: 2, model_or_route: 'm1' }),
    );
  });

  it('lists the candidates checked, lets you edit or drop them and saves the rest', async () => {
    const onSaved = open();
    await flush();
    await pickModel();
    generateButton().click();
    await vi.waitFor(() => expect(document.body.textContent).toContain('段落2摘要'));
    expect(findByText('保存选中（3）')).toBeDefined();

    const questions = [
      ...document.querySelectorAll<HTMLInputElement>('.eval-synth__item input[type="text"]'),
    ];
    expect(questions[0]?.getAttribute('maxlength')).toBe('500');
    typeInto(questions[0] as HTMLInputElement, '改过的问题1');
    document
      .querySelectorAll<HTMLInputElement>('.eval-synth__item input[type="checkbox"]')[1]
      ?.click();
    await flush();

    findByText('保存选中（2）')?.click();
    await vi.waitFor(() =>
      expect(batchCreateEvalCases).toHaveBeenCalledWith('kb1', [
        { question: '改过的问题1', expected_paragraph_ids: ['p1'] },
        { question: '问题3', expected_paragraph_ids: ['p3'] },
      ]),
    );
    await vi.waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(document.querySelector('.el-message')?.textContent).toContain('已保存 1 条评测用例');
  });

  it('keeps only as many checked cases as the set has room for', async () => {
    open(1);
    await flush();
    await pickModel();
    generateButton().click();
    await vi.waitFor(() => expect(document.body.textContent).toContain('段落3摘要'));
    findByText('保存选中（1）')?.click();
    await vi.waitFor(() =>
      expect(batchCreateEvalCases).toHaveBeenCalledWith('kb1', [
        { question: '问题1', expected_paragraph_ids: ['p1'] },
      ]),
    );
  });
});
