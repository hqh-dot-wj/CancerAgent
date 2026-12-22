import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import type { ParagraphOut } from '@/api/knowledgeDocuments';
import { getParagraph, updateParagraph } from '@/api/knowledgeParagraphs';
import {
  hitTest,
  type HitOut,
  type HitTestOut,
  type RetrievalTraceOut,
} from '@/api/knowledgeRetrieval';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import HitTestTab from './HitTestTab.vue';

vi.mock('@/api/knowledgeRetrieval', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeRetrieval')>()),
  hitTest: vi.fn(),
}));

vi.mock('@/api/knowledgeParagraphs', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeParagraphs')>()),
  getParagraph: vi.fn(),
  updateParagraph: vi.fn(),
}));

function kb(actions: string[]): KnowledgeBaseOut {
  return {
    id: 'kb1',
    name: '制度',
    status: 'active',
    rerank_model_or_route: null,
    retrieval_defaults: { top_n: 5, rerank_threshold: null, max_vector_distance: null },
    my_actions: actions,
  } as KnowledgeBaseOut;
}

const VIEWER = kb(['view', 'use']);
const EDITOR = kb(['view', 'use', 'edit']);

const HIT: HitOut = {
  paragraph_id: 'p1',
  document_id: 'd1',
  document_name: '员工手册.pdf',
  title_path: ['第一章'],
  content: '命中卡片里的正文',
  page_start: 1,
  page_end: 1,
  chunk_ids: ['c1'],
  token_count: 20,
  scores: { rrf: 0.03, rerank: 0.9, vector_distance: null },
};

const PARAGRAPH: ParagraphOut = {
  id: 'p1',
  position: 3,
  title_path: ['第一章', '年假'],
  content: '段落的完整正文',
  page_start: 1,
  page_end: 2,
  token_count: 42,
  enabled: true,
  question_count: 2,
  origin: 'parsed',
};

const TRACE = {
  query_terms: ['年假'],
  options: { top_n: 5, rerank: true },
  routes: [],
  rerank: null,
  candidates: [],
  total_ms: 10,
} as unknown as RetrievalTraceOut;

async function searchFor(question: string): Promise<void> {
  typeInto(document.querySelector<HTMLTextAreaElement>('textarea[name="query"]')!, question);
  await flush();
  findByText('检索')?.click();
  await flush();
}

function modelSelect(label: string): Element | null {
  return document.querySelector(`[aria-label="${label}"]`);
}

describe('HitTestTab actions', () => {
  beforeEach(() => {
    vi.mocked(hitTest)
      .mockReset()
      .mockResolvedValue({ results: [HIT], trace: TRACE } as HitTestOut);
    vi.mocked(getParagraph).mockReset().mockResolvedValue(PARAGRAPH);
    vi.mocked(updateParagraph).mockReset().mockResolvedValue(PARAGRAPH);
  });

  afterEach(unmountAll);

  it('offers the rerank and rewrite models only to editors', async () => {
    mount(HitTestTab, { kb: VIEWER });
    await flush();
    expect(modelSelect('重排模型')).toBeNull();
    expect(modelSelect('改写模型')).toBeNull();
    unmountAll();

    mount(HitTestTab, { kb: EDITOR });
    await flush();
    expect(modelSelect('重排模型')).not.toBeNull();
    expect(modelSelect('改写模型')).not.toBeNull();
  });

  it('explains the 403 when a model override is not allowed', async () => {
    vi.mocked(hitTest).mockRejectedValue(
      new ProblemDetailError({
        type: 'about:blank',
        title: 'Forbidden',
        status: 403,
        code: 'HIT_TEST_MODEL_OVERRIDE_FORBIDDEN',
      }),
    );
    mount(HitTestTab, { kb: VIEWER });
    await flush();
    await searchFor('年假');
    await vi.waitFor(() =>
      expect(document.querySelector('.el-message')?.textContent).toContain('自选模型需要编辑权限'),
    );
  });

  it('edits the real paragraph online, then refreshes the figures and replays', async () => {
    const onChanged = vi.fn();
    mount(HitTestTab, { kb: EDITOR, onChanged });
    await flush();
    await searchFor('年假');

    findByText('在线纠偏')?.click();
    await vi.waitFor(() =>
      expect(getParagraph).toHaveBeenCalledWith(
        { kbId: 'kb1', documentId: 'd1', paragraphId: 'p1' },
        expect.any(AbortSignal),
      ),
    );
    const content = await vi.waitFor(() => {
      const box = document.querySelector<HTMLTextAreaElement>('textarea[name="paragraph_content"]');
      expect(box?.value).toBe('段落的完整正文');
      return box as HTMLTextAreaElement;
    });
    const dialog = content.closest('.el-dialog') as HTMLElement;
    expect([...dialog.querySelectorAll('.el-tag')].map((tag) => tag.textContent?.trim())).toEqual([
      '第一章',
      '年假',
    ]);

    typeInto(content, '纠偏后的正文');
    await flush();
    findByText('保存', 'button', dialog)?.click();
    await vi.waitFor(() =>
      expect(updateParagraph).toHaveBeenCalledWith(
        { kbId: 'kb1', documentId: 'd1', paragraphId: 'p1' },
        { title_path: ['第一章', '年假'], content: '纠偏后的正文' },
      ),
    );
    await vi.waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    await vi.waitFor(() => expect(hitTest).toHaveBeenCalledTimes(2));
  });

  it('does not open the editor when the paragraph is gone', async () => {
    vi.mocked(getParagraph).mockRejectedValue(
      new ProblemDetailError({
        type: 'about:blank',
        title: 'Not Found',
        status: 404,
        code: 'PARAGRAPH_NOT_FOUND',
      }),
    );
    mount(HitTestTab, { kb: EDITOR });
    await flush();
    await searchFor('年假');
    findByText('在线纠偏')?.click();
    await vi.waitFor(() =>
      expect(document.querySelector('.el-message')?.textContent).toContain('段落不存在'),
    );
    expect(document.querySelector('textarea[name="paragraph_content"]')).toBeNull();
  });
});
