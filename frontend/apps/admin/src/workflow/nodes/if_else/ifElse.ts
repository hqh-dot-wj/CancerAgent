import { newCondition } from '../../controls/conditionRules';
import type { Graph, NodeConfigOf, NodeOf } from '../../dsl/types';
import { nextOutletId } from './outletIds';

/**
 * 条件分支（agent-v1.md 第 3.2 节，后端 app/agent/dsl/nodes/if_else.py）：cases 是 1–10 个分支，按顺序判断，
 * 第一个成立的走它的出口（分支的 id），都不成立走 else。
 */

export type IfElseConfig = NodeConfigOf<'if_else'>;
export type IfElseCase = NonNullable<IfElseConfig['cases']>[number];

/** 分支数：上限同后端 IF_ELSE_CASES_MAX，下限同发布校验 */
export const CASES_MIN = 1;
export const CASES_MAX = 10;
export const CASE_ID_PREFIX = 'case';

export function casesOf(node: NodeOf<'if_else'>): readonly IfElseCase[] {
  return node.config?.cases ?? [];
}

/** 新的分支：id 不和这个节点用过的重复，条件是一行空的比较 */
export function newCase(graph: Graph, node: NodeOf<'if_else'>): IfElseCase {
  const taken = casesOf(node).map((item) => item.id);
  return { id: nextOutletId(graph, node.id, taken, CASE_ID_PREFIX), condition: newCondition() };
}
