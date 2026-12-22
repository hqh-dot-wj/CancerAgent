import { HANDLE_BODY, HANDLE_OUT } from './nodeIo';
import { containerParents } from './scope';
import type { Graph, IssueCode } from './types';

/**
 * 连线时的即时检查（admin-agent-v1.md 第 4.6 节）：画布的 <VueFlow :is-valid-connection> 用它，
 * 不合法的线连不上，也不弹提示。其余问题（悬空的线、到不了回复或结束、引用不在上游……）等保存后由服务端报。
 * 纯函数放在 dsl/：M2.2 的 canvas/connect.ts 从这里转出。共用样例里每条线报出的码都要是期望问题的子集。
 */

/** 一条要连的线；字段同 Vue Flow 的 Connection，能直接传它 */
export interface Connection {
  readonly source: string;
  readonly target: string;
  /** 不带时是 out */
  readonly sourceHandle?: string | null;
}

/** 在现有的图上从 from 往下游走，能不能走到 to（不看出口名，悬空的线不算） */
function leadsTo(graph: Graph, from: string, to: string): boolean {
  const seen = new Set([from]);
  const queue = [from];
  for (let next = queue.shift(); next !== undefined; next = queue.shift()) {
    for (const edge of graph.edges ?? []) {
      if (edge.source !== next || seen.has(edge.target)) {
        continue;
      }
      if (edge.target === to) {
        return true;
      }
      seen.add(edge.target);
      queue.push(edge.target);
    }
  }
  return false;
}

function duplicated(graph: Graph, connection: Connection, handle: string): boolean {
  return (graph.edges ?? []).some(
    (edge) =>
      edge.source === connection.source &&
      edge.target === connection.target &&
      edge.source_handle === handle,
  );
}

/**
 * 容器边界（agent-v1.md 第 28.2 节）：容器 X 的 body 只能连向 X 里面的节点，连向别处都算跨边界；
 * 别的出口两端要在同一个作用域里。作用域同服务端，取 containerParents：parent_id 指向的不是容器的
 * 按主图上的节点算；两端有不在图里的不算
 */
function crossesContainer(graph: Graph, connection: Connection, handle: string): boolean {
  const parents = containerParents(graph);
  const sourceParent = parents.get(connection.source);
  const targetParent = parents.get(connection.target);
  if (sourceParent === undefined || targetParent === undefined) {
    return false;
  }
  if (handle === HANDLE_BODY) {
    return targetParent !== connection.source;
  }
  return sourceParent !== targetParent;
}

/**
 * 这条线连上会有什么问题：连到自己或成环为 CYCLE，跨容器边界为 CONTAINER_EDGE_CROSSING；
 * 同一组 (source, source_handle, target) 已经有了为 EDGE_DUPLICATE（服务端保存时整个拒绝）。没有问题为 null。
 */
export function connectionIssue(graph: Graph, connection: Connection): IssueCode | null {
  const handle = connection.sourceHandle ?? HANDLE_OUT;
  if (duplicated(graph, connection, handle)) {
    return 'EDGE_DUPLICATE';
  }
  if (connection.source === connection.target) {
    return 'CYCLE';
  }
  if (crossesContainer(graph, connection, handle)) {
    return 'CONTAINER_EDGE_CROSSING';
  }
  return leadsTo(graph, connection.target, connection.source) ? 'CYCLE' : null;
}
