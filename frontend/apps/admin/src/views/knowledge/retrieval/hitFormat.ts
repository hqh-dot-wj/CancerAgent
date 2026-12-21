import type { HitOut } from '@/api/knowledgeRetrieval';

/** 路名与后端 app/knowledge/retrieval/trace.py 一致：关键词路 kw，向量路 v:<空间 id> */
export const KEYWORD_ROUTE = 'kw';
export const VECTOR_ROUTE_PREFIX = 'v:';

const RRF_DIGITS = 4;
const SCORE_DIGITS = 3;
const TITLE_SEPARATOR = ' / ';

export type ScoreKind = 'rrf' | 'rerank' | 'distance';

export interface ScoreItem {
  kind: ScoreKind;
  value: string;
}

/** 卡片上的分数：RRF 总有，重排分、向量距离没有时不出现 */
export function hitScores(scores: HitOut['scores'] | undefined): ScoreItem[] {
  if (!scores) {
    return [];
  }
  const items: ScoreItem[] = [{ kind: 'rrf', value: scores.rrf.toFixed(RRF_DIGITS) }];
  if (scores.rerank !== null && scores.rerank !== undefined) {
    items.push({ kind: 'rerank', value: scores.rerank.toFixed(SCORE_DIGITS) });
  }
  if (scores.vector_distance !== null && scores.vector_distance !== undefined) {
    items.push({ kind: 'distance', value: scores.vector_distance.toFixed(SCORE_DIGITS) });
  }
  return items;
}

export function titlePath(hit: Pick<HitOut, 'title_path'>): string {
  return (hit.title_path ?? []).join(TITLE_SEPARATOR);
}

/** 页码：没有页码返回 null；只有一页（或没有结束页）时 end 为 null */
export function pageRange(
  hit: Pick<HitOut, 'page_start' | 'page_end'>,
): { start: number; end: number | null } | null {
  if (hit.page_start === null || hit.page_start === undefined) {
    return null;
  }
  const end = hit.page_end ?? null;
  return { start: hit.page_start, end: end !== null && end !== hit.page_start ? end : null };
}

export type RouteKind = 'keyword' | 'vector' | 'other';

export function routeKind(route: string): RouteKind {
  if (route === KEYWORD_ROUTE) {
    return 'keyword';
  }
  return route.startsWith(VECTOR_ROUTE_PREFIX) ? 'vector' : 'other';
}
