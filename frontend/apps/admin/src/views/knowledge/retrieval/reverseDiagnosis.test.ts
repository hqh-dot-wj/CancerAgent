import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { defineComponent, h, ref } from 'vue';
import { addTerms, type KnowledgeBaseOut, updateKnowledgeBase } from '@/api/knowledge';
import {
  type CandidatePreviewOut,
  hitTest,
  type HitTestOut,
  listMissedQueries,
  type MissedQueryOut,
  recordMissedQuery,
  updateMissedQueryStatus,
} from '@/api/knowledgeRetrieval';
import { findByText, flush, mount, probeTableColumns, typeInto, unmountAll } from '@/testing';
import MissedQueriesSection from '../eval/MissedQueriesSection.vue';
import { provideDiagnoseBridge } from '../tabs';
import HitTestTab from './HitTestTab.vue';
import {
  candidatesAt,
  diagnoseCandidates,
  floorThreshold,
  summarizeFunnel,
} from './reverseDiagnosis';

vi.mock('@/api/knowledge', async (original) => ({
  ...(await original<typeof import('@/api/knowledge')>()),
  addTerms: vi.fn(),
  updateKnowledgeBase: vi.fn(),
}));

vi.mock('@/api/knowledgeRetrieval', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeRetrieval')>()),
  hitTest: vi.fn(),
  recordMissedQuery: vi.fn(),
  listMissedQueries: vi.fn(),
  updateMissedQueryStatus: vi.fn(),
}));

const EDITOR_KB = {
  id: 'kb1',
  name: '财务制度',
  status: 'active',
  space_id: 1,
  rerank_model_or_route: '@rerank',
  retrieval_defaults: {
    top_n: 5,
    vector_weight: 1,
    keyword_weight: 1,
    rrf_k: 60,
    candidates_per_route: 50,
    rerank_candidates: 40,
    rerank_threshold: 0.6,
    max_vector_distance: null,
    token_budget: 3000,
    neighbor_window: 0,
  },
  my_actions: ['view', 'use', 'edit'],
} as KnowledgeBaseOut;

// 预览只有摘要，没有整段正文（knowledge-admin-v2.md 决策 5）
function preview(chunk: string, paragraph: string, sourceType: number, snippet: string) {
  return {
    chunk_id: chunk,
    paragraph_id: paragraph,
    document_id: 'd1',
    document_name: '报销规范.pdf',
    title_path: ['第三章'],
    source_type: sourceType,
    snippet,
  } as CandidatePreviewOut;
}

const SAMPLE_OUTCOME: HitTestOut = {
  results: [
    {
      paragraph_id: 'p-kept',
      document_id: 'd1',
      document_name: '报销规范.pdf',
      title_path: ['第三章'],
      content: '差旅报销标准',
      page_start: 2,
      page_end: 2,
      chunk_ids: ['c-kept'],
      token_count: 20,
      scores: { rrf: 0.032, rerank: 0.85, vector_distance: 0.15 },
      context_before: ['上文背景段落'],
      context_after: ['下文补充段落'],
      matched_questions: ['出差怎么报销'],
    },
  ],
  candidate_previews: [
    preview('c-kept', 'p-kept', 1, '出差怎么报销'),
    preview('c-filtered', 'p-filtered', 0, '费用冲销操作指引正文'),
    preview('c-cut', 'p-cut', 0, '排在后面的候选'),
  ],
  trace: {
    query_terms: ['红冲', '报销'],
    expanded_terms: ['费用冲销'],
    rewritten_queries: ['红字发票怎么冲销'],
    options: {
      top_n: 1,
      rerank: true,
      vector_weight: 1,
      keyword_weight: 1,
      rrf_k: 60,
      candidates_per_route: 50,
      rerank_candidates: 40,
      rerank_threshold: 0.6,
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
        candidates: 3,
        embed_ms: null,
        sql_ms: 2.1,
        error: null,
      },
    ],
    rerank: {
      model_or_route: '@rerank',
      resolved_model: null,
      candidates: 3,
      ms: 42,
      degraded: null,
      error: null,
    },
    candidates: [
      {
        chunk_id: 'c-kept',
        paragraph_id: 'p-kept',
        ranks: { kw: 1 },
        route_scores: { kw: 0.2 },
        rrf: 0.032,
        rerank: 0.85,
        token_count: 40,
        outcome: 'returned',
      },
      {
        chunk_id: 'c-filtered',
        paragraph_id: 'p-filtered',
        ranks: { kw: 2 },
        rrf: 0.031,
        rerank: 0.548,
        token_count: 0,
        outcome: 'below_threshold',
      },
      {
        chunk_id: 'c-cut',
        paragraph_id: 'p-cut',
        ranks: { kw: 3 },
        rrf: 0.03,
        rerank: 0.72,
        token_count: 0,
        outcome: 'top_n_cut',
      },
    ],
    total_ms: 55,
  },
};

describe('reverseDiagnosis pure helpers', () => {
  it('takes each outcome from the backend and counts the drops per stage', () => {
    expect(floorThreshold(0.548)).toBe(0.54);
    const diagnosed = diagnoseCandidates(SAMPLE_OUTCOME);
    expect(
      diagnosed.map((c) => [c.chunkId, c.outcome, c.sourceKind, c.suggestedThreshold]),
    ).toEqual([
      ['c-kept', 'returned', 'question', 0.85],
      ['c-filtered', 'below_threshold', 'body', 0.54],
      ['c-cut', 'top_n_cut', 'body', 0.72],
    ]);
    expect(diagnosed[0]).toMatchObject({ routeScores: { kw: 0.2 }, tokenCount: 40 });

    const funnel = summarizeFunnel(SAMPLE_OUTCOME, diagnosed);
    expect(funnel).toMatchObject({
      outputCount: 1,
      topN: 1,
      rerankOn: true,
      rerankKept: 2,
      threshold: 0.6,
      fusedCount: 3,
      termCount: 2,
      questionHitCount: 1,
      drops: {
        rerank: [{ outcome: 'below_threshold', count: 1 }],
        output: [{ outcome: 'top_n_cut', count: 1 }],
      },
    });
    expect(candidatesAt(diagnosed, 'output').map((c) => c.chunkId)).toEqual(['c-kept', 'c-cut']);
    expect(candidatesAt(diagnosed, 'source').map((c) => c.chunkId)).toEqual(['c-kept']);
    expect(candidatesAt(diagnosed, 'fusion')).toHaveLength(3);
  });
});

describe('ReverseDiagnosisPanel & MissedQueriesSection integration', () => {
  beforeEach(() => {
    vi.mocked(hitTest).mockReset().mockResolvedValue(SAMPLE_OUTCOME);
    vi.mocked(updateKnowledgeBase).mockReset().mockResolvedValue(EDITOR_KB);
    vi.mocked(addTerms).mockReset().mockResolvedValue([]);
    vi.mocked(recordMissedQuery)
      .mockReset()
      .mockResolvedValue({} as MissedQueryOut);
    vi.mocked(updateMissedQueryStatus)
      .mockReset()
      .mockResolvedValue({} as MissedQueryOut);
    vi.mocked(listMissedQueries)
      .mockReset()
      .mockResolvedValue({
        items: [
          {
            id: 'm1',
            query_text: '红冲怎么走流程',
            source: 'hit_test',
            status: 'open',
            occurrences: 3,
            hit_count: 0,
            top_score: 0.548,
            created_at: '2026-12-21T08:00:00Z',
            last_seen_at: '2026-12-21T09:00:00Z',
          },
        ],
        next_cursor: null,
        has_more: false,
        total: 1,
        total_capped: false,
      });
  });

  afterEach(unmountAll);

  it('applies threshold from a filtered candidate, saves defaults, adds synonyms and records missed queries', async () => {
    const onChanged = vi.fn();
    const { root } = mount(HitTestTab, { kb: EDITOR_KB, onChanged });
    await flush();

    const queryBox = root.querySelector<HTMLTextAreaElement>('textarea[name="query"]')!;
    typeInto(queryBox, '红冲怎么报销');
    await flush();
    findByText('检索', 'button', root)?.click();
    await flush();

    // 邻段与命中关联问法展示
    expect(root.textContent).toContain('命中关联问法: 出差怎么报销');
    expect(root.textContent).toContain('上文背景段落');
    expect(root.textContent).toContain('下文补充段落');
    // 逆向漏斗按淘汰原因计数：低于阈值 1 条
    expect(root.querySelector('.reverse-bar')?.textContent).toContain('低于阈值 1');

    // 原地一键设为重排阈值并重跑
    findByText('设为重排阈值并重跑 (0.54)', 'button', root)?.click();
    await flush();
    expect(vi.mocked(hitTest).mock.calls[1]?.[1]).toEqual({
      query: '红冲怎么报销',
      options: { rerank: true, rerank_threshold: 0.54 },
    });

    // 一键固化为库默认参数
    findByText('存为库默认参数', 'button', root)?.click();
    await flush();
    expect(updateKnowledgeBase).toHaveBeenCalledWith('kb1', {
      retrieval_defaults: expect.objectContaining({ rerank_threshold: 0.54 }),
    });
    expect(onChanged).toHaveBeenCalled();

    // 切到双路召回一级，原地补同义词
    findByText('双路召回2 · 3', 'button', root)?.click();
    await flush();
    const termTag = [...root.querySelectorAll<HTMLElement>('.query-terms__tag')].find((el) =>
      el.textContent?.includes('红冲'),
    );
    termTag?.click();
    await flush();
    const synInput = root.querySelector<HTMLInputElement>('input[name="reverse_synonym"]')!;
    typeInto(synInput, '红字冲销');
    await flush();
    findByText('保存', 'button', root)?.click();
    await flush();
    expect(addTerms).toHaveBeenCalledWith('kb1', ['红冲 = 红字冲销']);

    // 记入待优化池
    findByText('记入待优化', 'button', root)?.click();
    await flush();
    expect(recordMissedQuery).toHaveBeenCalledWith('kb1', {
      query: '红冲怎么报销',
      hit_count: 1,
      top_score: 0.85,
      source: 'hit_test',
    });
  });

  it('jumps from MissedQueriesSection into HitTestTab reverse diagnosis and probes columns', async () => {
    const pendingQuery = ref<string | null>(null);
    const Host = defineComponent({
      setup() {
        provideDiagnoseBridge({
          pendingQuery,
          diagnose(q: string) {
            pendingQuery.value = q;
          },
        });
        return () =>
          h('div', [h(MissedQueriesSection, { kb: EDITOR_KB }), h(HitTestTab, { kb: EDITOR_KB })]);
      },
    });

    const { root } = mount(Host, {});
    await flush();

    const probe = probeTableColumns();
    expect(probe.failures).toEqual([]);

    findByText('逆向诊断', 'button', root)?.click();
    await flush();
    expect(hitTest).toHaveBeenCalledWith(
      'kb1',
      { query: '红冲怎么走流程', options: null },
      expect.any(AbortSignal),
    );

    findByText('标为已解决', 'button', root)?.click();
    await flush();
    expect(updateMissedQueryStatus).toHaveBeenCalledWith('kb1', 'm1', 'resolved');
  });
});
