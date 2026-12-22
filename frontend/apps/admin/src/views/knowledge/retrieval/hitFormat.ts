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

const SUB_QUERY_MARK = '#';

/** 改写出的子查询各跑一遍，路名带「#序号」（从 2 起），如 kw#2、v:1#2；原问题的路没有序号 */
export function splitRoute(route: string): { base: string; subQuery: number | null } {
  const at = route.lastIndexOf(SUB_QUERY_MARK);
  const index = at > 0 ? Number(route.slice(at + 1)) : Number.NaN;
  return Number.isInteger(index)
    ? { base: route.slice(0, at), subQuery: index }
    : { base: route, subQuery: null };
}

export function routeKind(route: string): RouteKind {
  const { base } = splitRoute(route);
  if (base === KEYWORD_ROUTE) {
    return 'keyword';
  }
  return base.startsWith(VECTOR_ROUTE_PREFIX) ? 'vector' : 'other';
}

type Translate = (key: string, values?: Record<string, unknown>) => string;

/** 路的显示名：「关键词」「向量」，子查询的路加「· 子查询 2」；认不出的路原样显示 */
export function routeLabel(route: string, t: Translate): string {
  const kind = routeKind(route);
  const { base, subQuery } = splitRoute(route);
  const name = kind === 'other' ? base : t(`kbRetrieval.trace.${kind}`);
  return subQuery === null ? name : `${name} · ${t('kbRetrieval.trace.subQuery', { n: subQuery })}`;
}
