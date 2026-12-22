import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { addParagraphQuestions } from '@/api/knowledgeParagraphs';
import { hitTest, type HitOut, type HitTestOut } from '@/api/knowledgeRetrieval';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import BindQuestionDialog from './BindQuestionDialog.vue';

vi.mock('@/api/knowledgeParagraphs', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeParagraphs')>()),
  addParagraphQuestions: vi.fn(),
}));

vi.mock('@/api/knowledgeRetrieval', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeRetrieval')>()),
  hitTest: vi.fn(),
}));

const PRESET = { documentId: 'd1', paragraphId: 'p1' };

function hit(n: number): HitOut {
  return {
    paragraph_id: `p${n}`,
    document_id: 'd1',
    document_name: '报销规范.pdf',
    title_path: ['第三章'],
    content: `段落${n}`,
    page_start: null,
    page_end: null,
    chunk_ids: [`c${n}`],
    token_count: 20,
    scores: { rrf: 0.03, rerank: null, vector_distance: null },
  };
}

function questionInput(): HTMLInputElement {
  return document.querySelector<HTMLInputElement>(
    'input[name="bind_question"]',
  ) as HTMLInputElement;
}

function saveButton(): HTMLButtonElement {
  return findByText('保存') as HTMLButtonElement;
}

function open(props: Record<string, unknown>) {
  const onBound = vi.fn();
  const mounted = mount(BindQuestionDialog, {
    kbId: 'kb1',
    initialQuestion: '红冲怎么报销',
    presetTarget: null,
    modelValue: true,
    onBound,
    ...props,
  });
  return { ...mounted, onBound };
}

describe('BindQuestionDialog', () => {
  beforeEach(() => {
    vi.mocked(addParagraphQuestions)
      .mockReset()
      .mockResolvedValue([{ id: 'q1', paragraph_id: 'p1', question: '红冲怎么报销' }]);
    vi.mocked(hitTest)
      .mockReset()
      .mockResolvedValue({ results: [hit(1), hit(2)] } as HitTestOut);
  });

  afterEach(unmountAll);

  it('caps the question at 300 characters and trims a longer hit-test question', async () => {
    open({ initialQuestion: '问'.repeat(500), presetTarget: PRESET });
    await flush();
    expect(questionInput().getAttribute('maxlength')).toBe('300');
    expect(questionInput().value).toHaveLength(300);
  });

  it('binds the question to the preset paragraph and says so', async () => {
    const { onBound } = open({ presetTarget: PRESET });
    await flush();
    expect(document.querySelector('input[name="bind_keyword"]')).toBeNull();
    saveButton().click();
    await vi.waitFor(() =>
      expect(addParagraphQuestions).toHaveBeenCalledWith(
        { kbId: 'kb1', documentId: 'd1', paragraphId: 'p1' },
        ['红冲怎么报销'],
      ),
    );
    await vi.waitFor(() => expect(onBound).toHaveBeenCalled());
    expect(document.querySelector('.el-message')?.textContent).toContain('已绑定关联问法');
  });

  it('says the question already exists instead of claiming success when nothing was added', async () => {
    vi.mocked(addParagraphQuestions).mockResolvedValue([]);
    const { onBound } = open({ presetTarget: PRESET });
    await flush();
    saveButton().click();
    await vi.waitFor(() =>
      expect(document.querySelector('.el-message')?.textContent).toContain('已存在'),
    );
    expect(document.body.textContent).not.toContain('已绑定关联问法');
    expect(onBound).not.toHaveBeenCalled();
  });

  it('finds paragraphs without rerank and binds to the single one picked', async () => {
    open({});
    await flush();
    expect(saveButton().disabled).toBe(true);

    const keyword = document.querySelector<HTMLInputElement>('input[name="bind_keyword"]');
    typeInto(keyword as HTMLInputElement, '红字冲销');
    await flush();
    findByText('找段落')?.click();
    await vi.waitFor(() =>
      expect(hitTest).toHaveBeenCalledWith(
        'kb1',
        { query: '红字冲销', options: { rerank: false } },
        expect.any(AbortSignal),
      ),
    );
    await flush();
    const boxes = [
      ...document.querySelectorAll<HTMLInputElement>('.hit-card input[type="checkbox"]'),
    ];
    expect(boxes).toHaveLength(2);
    boxes[1]?.click();
    await flush();
    expect(boxes[0]?.disabled).toBe(true);

    saveButton().click();
    await vi.waitFor(() =>
      expect(addParagraphQuestions).toHaveBeenCalledWith(
        { kbId: 'kb1', documentId: 'd1', paragraphId: 'p2' },
        ['红冲怎么报销'],
      ),
    );
  });
});
