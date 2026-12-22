import { HANDLE_ERROR, HANDLE_OUT, nodeHandles } from './nodeIo';
import type { AnyNode, Edge, Graph, GraphLayout, NodePosition } from './types';

/**
 * 图的结构操作（admin-agent-v1.md 第 4.2 节的操作清单）：新建、删除、移动节点，连线、删线、复制、整理布局。
 * 全是纯函数，返回新图：没变的节点、线沿用旧对象；什么都没变时原样返回 graph。
 * 不查合不合法（连线的即时检查在 connect.ts，其余问题等保存后由服务端报）。
 */

/** 画布上的一个点；容器内的节点相对容器 */
export interface Point {
  readonly x: number;
  readonly y: number;
}

/** 一条线：DSL 的线没有 id，(source, source_handle, target) 唯一 */
export type EdgeKey = Pick<Edge, 'source' | 'source_handle' | 'target'>;

/** 线的出口：旧数据里可能没写，缺省是 out */
export function handleOf(edge: Pick<Edge, 'source_handle'>): string {
  return edge.source_handle || HANDLE_OUT;
}

export function sameEdge(a: EdgeKey, b: EdgeKey): boolean {
  return a.source === b.source && a.target === b.target && handleOf(a) === handleOf(b);
}

function hasNode(graph: Graph, nodeId: string): boolean {
  return (graph.nodes ?? []).some((node) => node.id === nodeId);
}

function toEdge(key: EdgeKey): Edge {
  return { source: key.source, source_handle: handleOf(key), target: key.target };
}

/** 新建节点，position 写进 layout；带 edge 时同时连上（出口的「+」：新建和连线是一次操作） */
export function addNode(
  graph: Graph,
  node: AnyNode,
  position: NodePosition,
  edge?: EdgeKey,
): Graph {
  if (hasNode(graph, node.id)) {
    return graph;
  }
  const edges = graph.edges ?? [];
  const connect = edge && !edges.some((item) => sameEdge(item, edge)) ? [toEdge(edge)] : [];
  return {
    ...graph,
    nodes: [...(graph.nodes ?? []), node],
    edges: connect.length > 0 ? [...edges, ...connect] : edges,
    layout: { ...graph.layout, [node.id]: position },
  };
}

/** 要删的节点，加上被删容器里的节点（逐层往里找） */
function withChildren(graph: Graph, nodeIds: readonly string[]): Set<string> {
  const removed = new Set(nodeIds);
  let grew = removed.size > 0;
  while (grew) {
    grew = false;
    for (const node of graph.nodes ?? []) {
      if (node.parent_id && removed.has(node.parent_id) && !removed.has(node.id)) {
        removed.add(node.id);
        grew = true;
      }
    }
  }
  return removed;
}

function withoutKeys(layout: GraphLayout | undefined, ids: ReadonlySet<string>): GraphLayout {
  return Object.fromEntries(Object.entries(layout ?? {}).filter(([id]) => !ids.has(id)));
}

/**
 * 删节点：一并删掉相连的线、它们的位置，以及容器里的节点；edges 是同时选中要删的其余连线
 * （Delete 键一次删掉选中的节点和线，是一次操作）。
 */
export function removeNodes(
  graph: Graph,
  nodeIds: readonly string[],
  edges: readonly EdgeKey[] = [],
): Graph {
  const removed = withChildren(graph, nodeIds);
  const nodes = (graph.nodes ?? []).filter((node) => !removed.has(node.id));
  const keptEdges = (graph.edges ?? []).filter(
    (edge) =>
      !removed.has(edge.source) &&
      !removed.has(edge.target) &&
      !edges.some((key) => sameEdge(key, edge)),
  );
  if (
    nodes.length === (graph.nodes ?? []).length &&
    keptEdges.length === (graph.edges ?? []).length
  ) {
    return graph;
  }
  return { ...graph, nodes, edges: keptEdges, layout: withoutKeys(graph.layout, removed) };
}

/** 拖动结束：节点的新位置（容器的宽高不变）；图里没有的节点忽略 */
export function moveNodes(graph: Graph, positions: Readonly<Record<string, Point>>): Graph {
  const layout: GraphLayout = { ...graph.layout };
  let moved = false;
  for (const [nodeId, point] of Object.entries(positions)) {
    const current = layout[nodeId];
    if (!hasNode(graph, nodeId) || (current?.x === point.x && current.y === point.y)) {
      continue;
    }
    layout[nodeId] = { ...current, x: point.x, y: point.y };
    moved = true;
  }
  return moved ? { ...graph, layout } : graph;
}

/** 连线；同一组 (source, source_handle, target) 已经有了时原样返回 */
export function addEdge(graph: Graph, edge: EdgeKey): Graph {
  const edges = graph.edges ?? [];
  if (edges.some((item) => sameEdge(item, edge))) {
    return graph;
  }
  return { ...graph, edges: [...edges, toEdge(edge)] };
}

export function removeEdges(graph: Graph, edges: readonly EdgeKey[]): Graph {
  return removeNodes(graph, [], edges);
}

/**
 * 出口删了，从它连出的线一并删：条件分支删一个条件、问题分类删一个类别时，面板只发一个 node.config，
 * 线在同一个操作里删掉（一条历史），免得留下 HANDLE_UNKNOWN。出口按 handlesOf 算，选了「走失败分支」时
 * 另算 error（M2.4）。不认识的类型不动。
 */
export function dropStaleOutletEdges(graph: Graph, nodeId: string): Graph {
  const node = (graph.nodes ?? []).find((item) => item.id === nodeId);
  const handles = node ? nodeHandles(node) : null;
  if (!node || handles === null) {
    return graph;
  }
  const allowed = new Set(handles);
  if (node.error_policy?.on_error === 'fail_branch') {
    allowed.add(HANDLE_ERROR);
  }
  const edges = graph.edges ?? [];
  const kept = edges.filter((edge) => edge.source !== nodeId || allowed.has(handleOf(edge)));
  return kept.length === edges.length ? graph : { ...graph, edges: kept };
}

/** 换个 id 的同一个节点：泛型展开保住类型（直接展开联合类型会丢掉 type 和 config 的对应） */
function withId<T extends AnyNode>(node: T, id: string): T {
  return { ...node, id };
}

/** 复制节点：配置、标题、错误策略、所在的容器照抄，新 id 由调用方按登记项取（ids.ts 的 nodeIdFor） */
export function duplicateNode(graph: Graph, nodeId: string, newId: string, position: Point): Graph {
  const source = (graph.nodes ?? []).find((node) => node.id === nodeId);
  if (!source) {
    return graph;
  }
  return addNode(graph, withId(source, newId), { x: position.x, y: position.y });
}

const POSITION_KEYS = ['x', 'y', 'width', 'height'] as const;

function samePosition(a: NodePosition | undefined, b: NodePosition | undefined): boolean {
  if (!a || !b) {
    return a === b;
  }
  return POSITION_KEYS.every((key) => (a[key] ?? null) === (b[key] ?? null));
}

/** 整理布局：整份换掉 layout；内容一样时原样返回 */
export function setLayout(graph: Graph, layout: GraphLayout): Graph {
  const current = graph.layout ?? {};
  const ids = Object.keys(layout);
  const same =
    ids.length === Object.keys(current).length &&
    ids.every((id) => samePosition(current[id], layout[id]));
  return same ? graph : { ...graph, layout: { ...layout } };
}

/** 和这些节点相连的线另一端的节点（不含它们自己） */
export function neighborsOf(graph: Graph, nodeIds: ReadonlySet<string>): string[] {
  const found = new Set<string>();
  for (const edge of graph.edges ?? []) {
    if (nodeIds.has(edge.source) && !nodeIds.has(edge.target)) {
      found.add(edge.target);
    }
    if (nodeIds.has(edge.target) && !nodeIds.has(edge.source)) {
      found.add(edge.source);
    }
  }
  return [...found];
}

/** 删节点时一起删掉的全部节点：removeNodes 删的就是这些 */
export function removedNodeIds(graph: Graph, nodeIds: readonly string[]): Set<string> {
  return withChildren(graph, nodeIds);
}
