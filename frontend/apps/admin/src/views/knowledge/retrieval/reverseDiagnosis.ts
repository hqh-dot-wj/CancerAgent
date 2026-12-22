import type {
  CandidateOutcome,
  CandidatePreviewOut,
  HitTestOut,
  TraceCandidateOut,
} from '@/api/knowledgeRetrieval';

/**
 * 逆向诊断漏斗纯计算逻辑：从最终输出往回倒查重排阈值、RRF 融合、双路召回与源分块类型。
 * 每条候选的去向取后端判定的 outcome（knowledge-admin-v2.md 第 3.5 节）；
 * 后端还没给 outcome 时按结果和阈值推断（进了结果、低于阈值、其余算超出条数）。
 */

export type ReverseStage = 'output' | 'rerank' | 'fusion' | 'recall' | 'source';

/** 淘汰发生在哪一级：重排一级没进重排、低于阈值；输出一级同段合并、超出条数、超出预算 */
export type DropStage = 'rerank' | 'output';

export const STAGE_DROPS: Readonly<Record<DropStage, readonly CandidateOutcome[]>> = {
  rerank: ['not_reranked', 'below_threshold'],
  output: ['merged', 'top_n_cut', 'budget_cut'],
};

/** 进了输出一级的候选（含在这一级被淘汰的） */
export const OUTPUT_OUTCOMES: readonly CandidateOutcome[] = ['returned', ...STAGE_DROPS.output];

export interface DiagnosedCandidate {
  chunkId: string;
  paragraphId: string;
  documentId: string | null;
  documentName: string;
  titlePath: readonly string[];
  sourceKind: 'body' | 'question';
  contentPreview: string;
  ranks: Record<string, number>;
  /** 各路原始分：向量路是距离（越小越近），关键词路是 ts_rank_cd */
  routeScores: Record<string, number>;
  rrf: number;
  rerank: number | null;
  tokenCount: number;
  outcome: CandidateOutcome;
  suggestedThreshold: number | null;
}

export interface OutcomeCount {
  outcome: CandidateOutcome;
  count: number;
}

export interface FunnelMetrics {
  outputCount: number;
  topN: number;
  /** 这次开了重排（含降级） */
  rerankOn: boolean;
  /** 过了重排一级的候选数 */
  rerankKept: number;
  threshold: number | null;
  fusedCount: number;
  routeHitsTotal: number;
  termCount: number;
  questionHitCount: number;
  /** 各级按淘汰原因计数，只含不为 0 的 */
  drops: Readonly<Record<DropStage, readonly OutcomeCount[]>>;
}

const QUESTION_SOURCE_TYPE = 1;
const HUNDRED = 100;

/** 向下截断到两位小数，保证将该候选分数设为新阈值时能放行该候选本身 */
export function floorThreshold(score: number): number {
  return Math.max(0, Math.floor(score * HUNDRED) / HUNDRED);
}

interface OutcomeContext {
  returned: ReadonlySet<string>;
  threshold: number | null;
}

function inferOutcome(cand: TraceCandidateOut, ctx: OutcomeContext): CandidateOutcome {
  if (cand.outcome) {
    return cand.outcome;
  }
  if (ctx.returned.has(cand.paragraph_id)) {
    return 'returned';
  }
  const rerank = cand.rerank ?? null;
  if (ctx.threshold !== null && rerank !== null && rerank < ctx.threshold) {
    return 'below_threshold';
  }
  return 'top_n_cut';
}

type PreviewFields = Pick<
  DiagnosedCandidate,
  'documentId' | 'documentName' | 'titlePath' | 'sourceKind' | 'contentPreview'
>;

const NO_PREVIEW: PreviewFields = {
  documentId: null,
  documentName: '',
  titlePath: [],
  sourceKind: 'body',
  contentPreview: '',
};

function extractPreview(preview: CandidatePreviewOut | undefined): PreviewFields {
  if (!preview) {
    return NO_PREVIEW;
  }
  return {
    documentId: preview.document_id ?? null,
    documentName: preview.document_name ?? '',
    titlePath: preview.title_path ?? [],
    sourceKind: preview.source_type === QUESTION_SOURCE_TYPE ? 'question' : 'body',
    contentPreview: preview.snippet ?? '',
  };
}

function thresholdOf(outcome: HitTestOut): number | null {
  const raw = outcome.trace.options.rerank_threshold ?? null;
  return typeof raw === 'number' ? raw : null;
}

export function diagnoseCandidates(outcome: HitTestOut): DiagnosedCandidate[] {
  const { results, trace, candidate_previews: previews = [] } = outcome;
  const previewByChunk = new Map<string, CandidatePreviewOut>(
    previews.map((item) => [item.chunk_id, item]),
  );
  const ctx: OutcomeContext = {
    returned: new Set(results.map((hit) => hit.paragraph_id)),
    threshold: thresholdOf(outcome),
  };
  return trace.candidates.map((cand) => {
    const rerank = cand.rerank ?? null;
    return {
      chunkId: cand.chunk_id,
      paragraphId: cand.paragraph_id,
      ...extractPreview(previewByChunk.get(cand.chunk_id)),
      ranks: cand.ranks ?? {},
      routeScores: cand.route_scores ?? {},
      rrf: cand.rrf,
      rerank,
      tokenCount: cand.token_count ?? 0,
      outcome: inferOutcome(cand, ctx),
      suggestedThreshold: rerank !== null ? floorThreshold(rerank) : null,
    };
  });
}

function countDrops(
  diagnosed: readonly DiagnosedCandidate[],
  stage: DropStage,
): readonly OutcomeCount[] {
  return STAGE_DROPS[stage]
    .map((item) => ({
      outcome: item,
      count: diagnosed.filter((cand) => cand.outcome === item).length,
    }))
    .filter((item) => item.count > 0);
}

function total(counts: readonly OutcomeCount[]): number {
  return counts.reduce((sum, item) => sum + item.count, 0);
}

export function summarizeFunnel(
  outcome: HitTestOut,
  diagnosed: readonly DiagnosedCandidate[],
): FunnelMetrics {
  const { results, trace } = outcome;
  const drops = {
    rerank: countDrops(diagnosed, 'rerank'),
    output: countDrops(diagnosed, 'output'),
  };
  const routeHitsTotal = trace.routes.reduce((sum, route) => sum + (route.candidates ?? 0), 0);
  const questionHitCount = results.filter((hit) => (hit.matched_questions?.length ?? 0) > 0).length;
  return {
    outputCount: results.length,
    topN: Number(trace.options.top_n ?? results.length),
    rerankOn: trace.rerank !== null && trace.rerank !== undefined,
    rerankKept: diagnosed.length - total(drops.rerank),
    threshold: thresholdOf(outcome),
    fusedCount: diagnosed.length,
    routeHitsTotal,
    termCount: trace.query_terms.length,
    questionHitCount,
    drops,
  };
}

/** 候选透视按漏斗选中的一级筛：输出一级看进了这一级的，源分块看关联问法块，其余看全部 */
export function candidatesAt(
  diagnosed: readonly DiagnosedCandidate[],
  stage: ReverseStage,
): DiagnosedCandidate[] {
  if (stage === 'output') {
    return diagnosed.filter((item) => OUTPUT_OUTCOMES.includes(item.outcome));
  }
  if (stage === 'source') {
    return diagnosed.filter((item) => item.sourceKind === 'question');
  }
  return [...diagnosed];
}
