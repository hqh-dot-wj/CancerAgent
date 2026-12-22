import type { CandidateOutcome } from '@/api/knowledgeRetrieval';
import type { StatusTone } from '@/components/common/types';
import { KEYWORD_ROUTE, type RouteKind, routeKind, splitRoute } from './hitFormat';

/** 候选透视里一条候选的格式：各路名次与原始分、淘汰原因的颜色 */

const KEYWORD_DIGITS = 4;
const DISTANCE_DIGITS = 3;

export interface RoutePart {
  route: string;
  kind: RouteKind;
  /** 这一路里的名次；这一路没召回它时为空 */
  rank: number | null;
  /** 原始分，已按位数格式化：关键词路是 ts_rank_cd，向量路是距离 */
  score: string | null;
}

function scoreText(kind: RouteKind, score: number | undefined): string | null {
  if (score === undefined) {
    return null;
  }
  return score.toFixed(kind === 'keyword' ? KEYWORD_DIGITS : DISTANCE_DIGITS);
}

/** 排序：原问题的路在子查询的路前面，同一个问题里关键词路在前 */
function routeOrder(route: string): [number, number, string] {
  const { base, subQuery } = splitRoute(route);
  return [subQuery ?? 1, base === KEYWORD_ROUTE ? 0 : 1, base];
}

function compareRoutes(a: string, b: string): number {
  const [subA, kindA, baseA] = routeOrder(a);
  const [subB, kindB, baseB] = routeOrder(b);
  return subA - subB || kindA - kindB || baseA.localeCompare(baseB);
}

/** 各路一项；名次和原始分按路名对上 */
export function routeParts(
  ranks: Readonly<Record<string, number>>,
  scores: Readonly<Record<string, number>>,
): RoutePart[] {
  const routes = [...new Set([...Object.keys(ranks), ...Object.keys(scores)])].sort(compareRoutes);
  return routes.map((route) => {
    const kind = routeKind(route);
    return { route, kind, rank: ranks[route] ?? null, score: scoreText(kind, scores[route]) };
  });
}

/** 进了结果绿色，低于阈值红色（可以调阈值放行），被条数、预算截掉黄色，其余灰色 */
export const OUTCOME_TONE: Readonly<Record<CandidateOutcome, StatusTone>> = {
  returned: 'success',
  below_threshold: 'danger',
  top_n_cut: 'warning',
  budget_cut: 'warning',
  merged: 'info',
  not_reranked: 'info',
};
