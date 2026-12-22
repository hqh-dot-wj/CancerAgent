import { VAR_TYPES } from '../../controls/labels';
import { arrayOf, elementOf } from '../../dsl/nodeIo';
import type { ScopeVariable } from '../../dsl/scope';
import { childIds } from '../../dsl/structure';
import type { Graph, NodeConfigOf, VarType } from '../../dsl/types';

/**
 * 迭代节点（agent-v1.md 第 28.1 节）的就地规则，同后端 app/agent/dsl/nodes/iteration.py：
 * 并行数 1–10、默认 1；某项出错时终止、跳过或记为空，默认终止。
 */

export type IterationConfig = NodeConfigOf<'iteration'>;
export type OnItemError = IterationConfig['on_item_error'];

export const PARALLELISM_MIN = 1;
export const PARALLELISM_MAX = 10;
export const PARALLELISM_DEFAULT = 1;
export const ON_ITEM_ERRORS: readonly OnItemError[] = ['terminate', 'skip', 'null'];
export const ON_ITEM_ERROR_DEFAULT: OnItemError = 'terminate';

/** 同共用样例 default-configs.json */
export function defaultIterationConfig(): IterationConfig {
  return {
    items: null,
    parallelism: PARALLELISM_DEFAULT,
    output: null,
    on_item_error: ON_ITEM_ERROR_DEFAULT,
  };
}

/** 「列表」只列数组 */
export const ITEMS_TYPES: readonly VarType[] = VAR_TYPES.filter((type) => elementOf(type) !== null);
/** 「收集的输出」：收起来要成数组，数组不能再套数组 */
export const OUTPUT_TYPES: readonly VarType[] = VAR_TYPES.filter((type) => arrayOf(type) !== null);

/** 「收集的输出」只列直接放在这个容器里的节点的输出 */
export function innerOutputs(graph: Graph, containerId: string): (item: ScopeVariable) => boolean {
  const inner = childIds(graph, containerId);
  return (item) => item.source === 'node' && inner.has(item.namespace);
}
