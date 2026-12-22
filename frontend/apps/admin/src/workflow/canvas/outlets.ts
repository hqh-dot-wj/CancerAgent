import { HANDLE_ERROR, HANDLE_OUT } from '../dsl/nodeIo';
import { handleOf } from '../dsl/structure';
import type { AnyNode, Graph } from '../dsl/types';
import type { NodeRegistry } from '../nodes/registry';

/**
 * 节点的出口由谁画（admin-agent-v1.md 第 4.4、15 节）：
 * - 出口恰好只有一个 out：外框自己画在右边；
 * - 多出口（条件分支、问题分类……）：卡片正文按 spec.outlets(config) 的顺序每个出口放一个 OutletRow；
 * - 选了「走失败分支」（M2.4）：外框在末尾加一行 error，各种节点都一样；
 * - 没登记的类型：外框画出已有的线用到的出口，线有处可接，但不能再连。
 */

export interface NodeOutlets {
  /** 外框画在右边的出口 */
  readonly frame: string | null;
  /** 外框在末尾加一行 error 出口 */
  readonly error: boolean;
  /** 没登记的类型：已有的线用到的出口 */
  readonly orphans: readonly string[];
  /** 全部出口 id，按显示顺序：变了要 updateNodeInternals */
  readonly all: readonly string[];
}

/** 登记项声明的出口，按显示顺序；没登记的类型为 null */
export function declaredOutlets(registry: NodeRegistry, node: AnyNode): string[] | null {
  const spec = registry.get(node.type);
  return spec ? spec.outlets(node.config ?? {}).map((outlet) => outlet.id) : null;
}

/** 从这个节点出去的线用到的出口 */
export function usedOutlets(graph: Graph, nodeId: string): string[] {
  const used = (graph.edges ?? []).filter((edge) => edge.source === nodeId).map(handleOf);
  return [...new Set(used)];
}

export function nodeOutlets(registry: NodeRegistry, graph: Graph, node: AnyNode): NodeOutlets {
  const declared = declaredOutlets(registry, node);
  if (declared === null) {
    const orphans = usedOutlets(graph, node.id);
    return { frame: null, error: false, orphans, all: orphans };
  }
  const error = node.error_policy?.on_error === 'fail_branch';
  const frame = declared.length === 1 && declared[0] === HANDLE_OUT ? HANDLE_OUT : null;
  return { frame, error, orphans: [], all: error ? [...declared, HANDLE_ERROR] : declared };
}
