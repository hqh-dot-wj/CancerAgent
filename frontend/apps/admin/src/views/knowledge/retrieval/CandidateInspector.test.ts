import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ParagraphOut } from '@/api/knowledgeDocuments';
import { getParagraph } from '@/api/knowledgeParagraphs';
import type {
  CandidatePreviewOut,
  HitTestOut,
  RetrievalTraceOut,
  TraceCandidateOut,
} from '@/api/knowledgeRetrieval';
import { findByText, flush, mount, unmountAll } from '@/testing';
import CandidateInspector from './CandidateInspector.vue';
import type { ReverseStage } from './reverseDiagnosis';

vi.mock('@/api/knowledgeParagraphs', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeParagraphs')>()),
  getParagraph: vi.fn(),
}));

// 预览只有摘要，没有整段正文（knowledge-admin-v2.md 决策 5）
function preview(chunk: string, sourceType: number, snippet: string): CandidatePreviewOut {
  return {
    chunk_id: chunk,
    paragraph_id: `p-${chunk}`,
    document_id: 'd1',
    document_name: '报销规范.pdf',
    title_path: ['第三章', '差旅'],
    source_type: sourceType,
    snippet,
  } as CandidatePreviewOut;
}

function candidate(chunk: string, extra: Partial<TraceCandidateOut>): TraceCandidateOut {
  return {
    chunk_id: chunk,
    paragraph_id: `p-${chunk}`,
    ranks: { kw: 1 },
    route_scores: {},
    rrf: 0.03,
    rerank: null,
    token_count: 0,
    ...extra,
  };
}

const CANDIDATES: TraceCandidateOut[] = [
  candidate('kept', { outcome: 'returned', rerank: 0.85, token_count: 120 }),
  candidate('low', {
    outcome: 'below_threshold',
    ranks: { 'kw#2': 1, 'v:1': 4, kw: 2 },
    route_scores: { kw: 0.12, 'v:1': 0.2041, 'kw#2': 0.08 },
    rrf: 0.031,
    rerank: 0.548,
  }),
  candidate('merged', { outcome: 'merged', rerank: 0.8 }),
  candidate('topn', { outcome: 'top_n_cut', rerank: 0.72 }),
  candidate('budget', { outcome: 'budget_cut', rerank: 0.7 }),
  candidate('nr', { outcome: 'not_reranked' }),
];

function outcomeWith(candidates: TraceCandidateOut[], previews: CandidatePreviewOut[] = []) {
  const trace = {
    query_terms: ['红冲'],
    options: { top_n: 1, rerank: true, rerank_threshold: 0.6 },
    routes: [],
    rerank: null,
    candidates,
    total_ms: 55,
  } as unknown as RetrievalTraceOut;
  return {
    results: [{ paragraph_id: 'p-kept' }],
    candidate_previews: previews,
    trace,
  } as unknown as HitTestOut;
}

const OUTCOME = outcomeWith(CANDIDATES, [
  preview('kept', 1, '出差怎么报销'),
  preview('low', 0, '费用冲销操作指引'),
]);

function open(stage: ReverseStage, outcome: HitTestOut = OUTCOME) {
  const onApplyThreshold = vi.fn();
  const mounted = mount(CandidateInspector, {
    kbId: 'kb1',
    outcome,
    stage,
    editable: false,
    onApplyThreshold,
  });
  return { ...mounted, onApplyThreshold };
}

function items(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>('.candidate-item')];
}

function texts(): string[] {
  return items().map((item) => item.textContent?.replace(/\s+/g, ' ').trim() ?? '');
}

/** 每条候选的去向（第一个标签） */
function outcomes(): string[] {
  return items().map((item) => item.querySelector('.el-tag')?.textContent?.trim() ?? '');
}

describe('CandidateInspector', () => {
  beforeEach(() => {
    vi.mocked(getParagraph).mockReset();
  });

  afterEach(unmountAll);

  it('names where every fused candidate ended up, with its ranks, raw scores and tokens', async () => {
    open('fusion');
    await flush();
    const all = texts();
    expect(all).toHaveLength(CANDIDATES.length);
    expect(outcomes()).toEqual([
      '进入结果',
      '低于阈值',
      '同段已入选',
      '超出条数',
      '超出预算',
      '未进重排',
    ]);
    expect(all[0]).toContain('关联问法');
    expect(all[0]).toContain('报销规范.pdf · 第三章 / 差旅');
    expect(all[0]).toContain('120 token');
    // 原问题的两路在前，改写出的子查询的路在后
    const scores = [...(items()[1]?.querySelectorAll('.candidate-item__scores span') ?? [])].map(
      (span) => span.textContent?.replace(/\s+/g, ' ').trim(),
    );
    expect(scores).toEqual([
      '关键词 #2 0.1200',
      '向量 #4 距离 0.204',
      '关键词 · 子查询 2 #1 0.0800',
      'RRF 0.0310',
      '重排 0.548',
    ]);
    expect(all[1]).toContain('费用冲销操作指引');
    expect(all[5]).not.toContain('重排 ');
  });

  it('shows the output stage with what reached it, and the source stage with question chunks', async () => {
    open('output');
    await flush();
    expect(outcomes()).toEqual(['进入结果', '同段已入选', '超出条数', '超出预算']);
    unmountAll();

    open('source');
    await flush();
    expect(texts()).toHaveLength(1);
    expect(texts()[0]).toContain('出差怎么报销');
  });

  it('offers the floored rerank score of a below-threshold candidate as the new threshold', async () => {
    const { onApplyThreshold } = open('rerank');
    await flush();
    expect(findByText('设为重排阈值并重跑 (0.72)')).toBeUndefined();
    findByText('设为重排阈值并重跑 (0.54)')?.click();
    expect(onApplyThreshold).toHaveBeenCalledWith(0.54);
  });

  it('fetches the full paragraph by id once when a candidate is expanded', async () => {
    vi.mocked(getParagraph).mockResolvedValue({
      id: 'p-low',
      content: '费用冲销操作指引的完整正文',
    } as ParagraphOut);
    open('fusion');
    await flush();
    const low = items()[1] as HTMLElement;
    // 没有预览（拿不到文档 id）的候选不能展开
    expect(findByText('展开', 'button', items()[2])).toBeUndefined();

    findByText('展开', 'button', low)?.click();
    await vi.waitFor(() => expect(low.textContent).toContain('完整正文'));
    expect(getParagraph).toHaveBeenCalledWith(
      { kbId: 'kb1', documentId: 'd1', paragraphId: 'p-low' },
      expect.any(AbortSignal),
    );

    findByText('收起', 'button', low)?.click();
    await flush();
    expect(low.textContent).not.toContain('完整正文');
    findByText('展开', 'button', low)?.click();
    await flush();
    expect(low.textContent).toContain('完整正文');
    expect(getParagraph).toHaveBeenCalledTimes(1);
  });

  it('pages through up to 100 candidates, 20 at a time, with the count in the pager', async () => {
    const many = Array.from({ length: 25 }, (_, index) =>
      candidate(`c${index}`, { outcome: 'top_n_cut', rrf: 0.03 - index / 10000 }),
    );
    const { root } = open('fusion', outcomeWith(many));
    await flush();
    expect(items()).toHaveLength(20);
    expect(root.querySelector('.candidate-inspector__pager')?.textContent).toContain('共 25 条');

    root.querySelector<HTMLElement>('.el-pagination .btn-next')?.click();
    await flush();
    expect(items()).toHaveLength(5);
  });

  it('infers where a candidate went when the backend did not say', async () => {
    const legacy = [
      candidate('kept', { rerank: 0.85 }),
      candidate('low', { rerank: 0.5 }),
      candidate('topn', { rerank: 0.7 }),
    ];
    expect(legacy.every((item) => item.outcome === undefined)).toBe(true);
    open('fusion', outcomeWith(legacy));
    await flush();
    expect(outcomes()).toEqual(['进入结果', '低于阈值', '超出条数']);
  });
});
