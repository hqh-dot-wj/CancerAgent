import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import {
  createEvalCase,
  EVAL_CASE_PARAGRAPHS_MAX,
  type EvalCaseOut,
  hitTest,
  type HitOut,
  type HitTestOut,
  type RetrievalTraceOut,
} from '@/api/knowledgeRetrieval';
import { findByText, flush, mount, probeTableColumns, typeInto, unmountAll } from '@/testing';
import HitTestTab from './HitTestTab.vue';

vi.mock('@/api/knowledgeRetrieval', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeRetrieval')>()),
  hitTest: vi.fn(),
  createEvalCase: vi.fn(),
}));

function kb(actions: string[]): KnowledgeBaseOut {
  return {
    id: 'kb1',
    name: '制度',
    status: 'active',
    space_id: 1,
    rerank_model_or_route: null,
    retrieval_defaults: {
      top_n: 5,
      vector_weight: 1,
      keyword_weight: 1,
      rrf_k: 60,
      candidates_per_route: 50,
      rerank_candidates: 40,
      rerank_threshold: null,
      max_vector_distance: null,
      token_budget: 3000,
    },
    my_actions: actions,
  } as KnowledgeBaseOut;
}

const VIEWER = kb(['view', 'use']);
const EDITOR = kb(['view', 'use', 'edit']);

function hit(n: number, scores: Partial<HitOut['scores']> = {}): HitOut {
  return {
    paragraph_id: `p${n}`,
    document_id: 'd1',
    document_name: '员工手册.pdf',
    title_path: ['第一章', `第${n}节`],
    content: `段落${n}的正文`,
    page_start: n,
    page_end: n,
    chunk_ids: [`c${n}`],
    token_count: 20,
    scores: { rrf: 0.0325, rerank: 0.912, vector_distance: 0.204, ...scores },
  };
}

const TRACE: RetrievalTraceOut = {
  query_terms: ['年假', '天数'],
  options: {
    top_n: 5,
    rerank: true,
    vector_weight: 1,
    keyword_weight: 1,
    rrf_k: 60,
    candidates_per_route: 50,
    rerank_candidates: 40,
    rerank_threshold: null,
    max_vector_distance: null,
    token_budget: 3000,
    neighbor_window: 0,
    tags: [],
    include_expired: false,
    rewrite_query: false,
  },
  routes: [
    {
      route: 'kw',
      space_id: null,
      kb_ids: ['kb1'],
      exact_scan: null,
      candidates: 12,
      embed_ms: null,
      sql_ms: 3.2,
      error: null,
    },
    {
      route: 'v:1',
      space_id: 1,
      kb_ids: ['kb1'],
      exact_scan: false,
      candidates: 50,
      embed_ms: 45.1,
      sql_ms: 8.4,
      error: null,
    },
  ],
  rerank: {
    model_or_route: '@rerank',
    resolved_model: null,
    candidates: 40,
    ms: 120.5,
    degraded: null,
    error: null,
  },
  candidates: [],
  total_ms: 180.2,
};

function outcome(results: HitOut[]): HitTestOut {
  return { results, trace: TRACE };
}

function textarea(): HTMLTextAreaElement {
  return document.querySelector<HTMLTextAreaElement>(
    'textarea[name="query"]',
  ) as HTMLTextAreaElement;
}

function searchButton(): HTMLButtonElement {
  return findByText('检索') as HTMLButtonElement;
}

function pressEnter(shiftKey = false): void {
  textarea().dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', shiftKey, bubbles: true }));
}

function numberInput(name: string): HTMLInputElement {
  return document.querySelector<HTMLInputElement>(`input[name="${name}"]`) as HTMLInputElement;
}

function checkboxes(): HTMLInputElement[] {
  return [...document.querySelectorAll<HTMLInputElement>('.hit-card input[type="checkbox"]')];
}

async function searchFor(question: string): Promise<void> {
  typeInto(textarea(), question);
  await flush();
  searchButton().click();
  await flush();
}

describe('HitTestTab', () => {
  beforeEach(() => {
    vi.mocked(hitTest).mockReset();
    vi.mocked(hitTest).mockResolvedValue(outcome([hit(1), hit(2)]));
    vi.mocked(createEvalCase).mockReset();
    vi.mocked(createEvalCase).mockResolvedValue({ id: 'case1' } as EvalCaseOut);
  });

  afterEach(unmountAll);

  it('searches on Enter, keeps Shift+Enter for a new line and blocks empty questions', async () => {
    mount(HitTestTab, { kb: VIEWER });
    await flush();
    expect(searchButton().disabled).toBe(true);

    typeInto(textarea(), '   ');
    await flush();
    expect(searchButton().disabled).toBe(true);
    pressEnter();
    await flush();
    expect(hitTest).not.toHaveBeenCalled();

    typeInto(textarea(), '年假有几天');
    await flush();
    expect(searchButton().disabled).toBe(false);
    pressEnter(true);
    await flush();
    expect(hitTest).not.toHaveBeenCalled();

    pressEnter();
    await flush();
    expect(hitTest).toHaveBeenCalledWith(
      'kb1',
      { query: '年假有几天', options: null },
      expect.any(AbortSignal),
    );
  });

  it('shows the defaults as placeholders and sends only the filled parameters', async () => {
    mount(HitTestTab, { kb: VIEWER });
    await flush();
    expect(numberInput('top_n').placeholder).toBe('5');
    expect(numberInput('rrf_k').placeholder).toBe('60');
    expect(numberInput('rerank_threshold').placeholder).toBe('不限');

    typeInto(numberInput('top_n'), '3');
    numberInput('top_n').dispatchEvent(new Event('change', { bubbles: true }));
    document.querySelector<HTMLElement>('.el-switch')?.click();
    await flush();
    expect(numberInput('rerank_candidates').disabled).toBe(true);

    await searchFor('年假');
    expect(vi.mocked(hitTest).mock.calls[0]?.[1]).toEqual({
      query: '年假',
      options: { rerank: false, top_n: 3 },
    });
  });

  it('shows each hit with the scores it has, or a single line when nothing matched', async () => {
    vi.mocked(hitTest).mockResolvedValueOnce(
      outcome([hit(1), hit(2, { rerank: null, vector_distance: null })]),
    );
    const { root } = mount(HitTestTab, { kb: VIEWER });
    await searchFor('年假');

    const cards = [...root.querySelectorAll('.hit-card')];
    expect(cards).toHaveLength(2);
    expect(cards[0]?.textContent).toContain('第一章 / 第1节');
    expect(cards[0]?.textContent).toContain('员工手册.pdf · 第 1 页');
    expect(cards[0]?.textContent).toContain('重排 0.912');
    expect(cards[0]?.textContent).toContain('距离 0.204');
    expect(cards[0]?.textContent).toContain('20 token');
    expect(cards[1]?.textContent).toContain('RRF 0.0325');
    expect(cards[1]?.textContent).not.toContain('重排');
    expect(cards[1]?.textContent).not.toContain('距离');

    vi.mocked(hitTest).mockResolvedValueOnce(outcome([]));
    searchButton().click();
    await flush();
    expect(root.querySelectorAll('.hit-card')).toHaveLength(0);
    expect(root.textContent).toContain('没有命中');
  });

  it('lets editors pick paragraphs and add them to the evaluation set', async () => {
    mount(HitTestTab, { kb: EDITOR });
    await searchFor('年假有几天');
    expect(findByText('加入评测集')).toBeUndefined();

    checkboxes()[1]?.click();
    await flush();
    typeInto(textarea(), '改过的问题');
    await flush();
    findByText('加入评测集')?.click();
    await flush();

    expect(createEvalCase).toHaveBeenCalledWith('kb1', {
      question: '年假有几天',
      expected_paragraph_ids: ['p2'],
    });
    expect(document.querySelector('.el-message')?.textContent).toContain('已加入评测集');
    expect(findByText('加入评测集')).toBeUndefined();
  });

  it('stops picking at the paragraph limit of a case', async () => {
    const many = Array.from({ length: EVAL_CASE_PARAGRAPHS_MAX + 1 }, (_, index) => hit(index));
    vi.mocked(hitTest).mockResolvedValueOnce(outcome(many));
    mount(HitTestTab, { kb: EDITOR });
    await searchFor('年假');

    for (const box of checkboxes().slice(0, EVAL_CASE_PARAGRAPHS_MAX)) {
      box.click();
      await flush();
    }
    expect(checkboxes().at(-1)?.disabled).toBe(true);
    expect(checkboxes()[0]?.disabled).toBe(false);
  });

  it('has no picking for viewers', async () => {
    mount(HitTestTab, { kb: VIEWER });
    await searchFor('年假');
    expect(checkboxes()).toHaveLength(0);
    expect(findByText('加入评测集')).toBeUndefined();
  });

  it('renders the execution details, collapsed by default', async () => {
    const { root } = mount(HitTestTab, { kb: VIEWER });
    await searchFor('年假');

    const detail = root.querySelector('.trace-detail') as HTMLElement;
    expect(detail.querySelector('.el-collapse-item.is-active')).toBeNull();
    const text = detail.textContent ?? '';
    expect(text).toContain('执行详情');
    expect([...detail.querySelectorAll('.el-tag')].map((tag) => tag.textContent?.trim())).toEqual(
      expect.arrayContaining(['年假', '天数', '正常']),
    );
    expect(text).toContain('关键词');
    expect(text).toContain('向量');
    expect(text).toContain('#1');
    expect(text).toContain('45.1 ms');
    expect(text).toContain('@rerank');
    expect(text).toContain('120.5 ms');
    expect(text).toContain('180.2 ms');

    const probe = probeTableColumns();
    expect(probe.failures).toEqual([]);
    expect(probe.probed).toBeGreaterThan(0);
  });

  it('marks a degraded rerank with its reason', async () => {
    vi.mocked(hitTest).mockResolvedValueOnce({
      results: [hit(1)],
      trace: {
        ...TRACE,
        rerank: { ...TRACE.rerank!, degraded: 'error', error: 'TimeoutError' },
      },
    });
    const { root } = mount(HitTestTab, { kb: VIEWER });
    await searchFor('年假');

    const text = root.querySelector('.trace-detail')?.textContent ?? '';
    expect(text).toContain('已降级');
    expect(text).toContain('TimeoutError');
  });
});
