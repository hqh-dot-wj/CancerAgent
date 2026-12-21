import type { CandidatePreviewOut, HitTestOut } from '@/api/knowledgeRetrieval';

/**
 * 逆向诊断漏斗纯计算逻辑：从最终输出往回倒查重排阈值过滤、RRF 融合、双路分词与源分块类型。
 */

export type ReverseStage = 'output' | 'rerank' | 'fusion' | 'recall' | 'source';

export type CandidateVerdict = 'kept' | 'filtered' | 'cut';

export interface DiagnosedCandidate {
  chunkId: string;
  paragraphId: string;
  documentId: string | null;
  documentName: string;
  sourceKind: 'body' | 'question';
  contentPreview: string;
  ranks: Record<string, number>;
  rrf: number;
  rerank: number | null;
  verdict: CandidateVerdict;
  suggestedThreshold: number | null;
}

export interface FunnelMetrics {
  outputCount: number;
  topN: number;
  rerankedCount: number;
  droppedByThreshold: number;
  threshold: number | null;
  fusedCount: number;
  routeHitsTotal: number;
  termCount: number;
  questionHitCount: number;
}

const QUESTION_SOURCE_TYPE = 1;
const HUNDRED = 100;

/** 向下截断到两位小数，保证将该候选分数设为新阈值时能放行该候选本身 */
export function floorThreshold(score: number): number {
  return Math.max(0, Math.floor(score * HUNDRED) / HUNDRED);
}

function resolveVerdict(
  keptParagraphs: ReadonlySet<string>,
  paragraphId: string,
  rerank: number | null,
  threshold: number | null,
): CandidateVerdict {
  if (keptParagraphs.has(paragraphId)) {
    return 'kept';
  }
  if (threshold !== null && rerank !== null && rerank < threshold) {
    return 'filtered';
  }
  return 'cut';
}

function extractPreview(preview: CandidatePreviewOut | undefined) {
  return {
    documentId: preview?.document_id ?? null,
    documentName: preview?.document_name ?? '',
    sourceKind: (preview?.source_type === QUESTION_SOURCE_TYPE ? 'question' : 'body') as
      'body' | 'question',
    contentPreview: preview?.snippet ?? '',
  };
}

export function diagnoseCandidates(outcome: HitTestOut): DiagnosedCandidate[] {
  const { results, trace, candidate_previews: previews = [] } = outcome;
  const previewByChunk = new Map<string, CandidatePreviewOut>(
    previews.map((item) => [item.chunk_id, item]),
  );
  const keptParagraphs = new Set(results.map((hit) => hit.paragraph_id));
  const rawThreshold = trace.options.rerank_threshold ?? null;
  const threshold = typeof rawThreshold === 'number' ? rawThreshold : null;

  return trace.candidates.map((cand) => {
    const rerank = cand.rerank ?? null;
    return {
      chunkId: cand.chunk_id,
      paragraphId: cand.paragraph_id,
      ...extractPreview(previewByChunk.get(cand.chunk_id)),
      ranks: cand.ranks ?? {},
      rrf: cand.rrf,
      rerank,
      verdict: resolveVerdict(keptParagraphs, cand.paragraph_id, rerank, threshold),
      suggestedThreshold: rerank !== null ? floorThreshold(rerank) : null,
    };
  });
}

export function summarizeFunnel(
  outcome: HitTestOut,
  diagnosed: readonly DiagnosedCandidate[],
): FunnelMetrics {
  const { results, trace } = outcome;
  const rawThreshold = trace.options.rerank_threshold ?? null;
  const threshold = typeof rawThreshold === 'number' ? rawThreshold : null;
  const droppedByThreshold = diagnosed.filter((item) => item.verdict === 'filtered').length;
  const rerankedCount = diagnosed.filter((item) => item.rerank !== null).length;
  const routeHitsTotal = trace.routes.reduce((sum, route) => sum + (route.candidates ?? 0), 0);
  const questionHitCount = results.filter((hit) => (hit.matched_questions?.length ?? 0) > 0).length;
  return {
    outputCount: results.length,
    topN: Number(trace.options.top_n ?? results.length),
    rerankedCount,
    droppedByThreshold,
    threshold,
    fusedCount: diagnosed.length,
    routeHitsTotal,
    termCount: trace.query_terms.length,
    questionHitCount,
  };
}
