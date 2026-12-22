import type { EdgeChange, Edge as FlowEdge, Node as FlowNode, NodeChange } from '@xyflow/vue';
import type { GraphOp } from '../dsl/graph';
import { type EdgeKey, handleOf, type Point } from '../dsl/structure';
import type { AnyNode, Graph, GraphLayout, Issue, NodePosition } from '../dsl/types';
import { connectionIssue, type Connection } from './connect';
import type { Size } from './layout';

/**
 * DSL 和 Vue Flow 的映射（admin-agent-v1.md 第 4.2 节）：草稿图推导 Vue Flow 的节点和连线，不反向同步；
 * Vue Flow 的变更翻译成编辑器的操作。纯函数，不经 Vue Flow 测。
 * 画布用受控模式（单向 :nodes、:edges）：Vue Flow 自己什么都不改，拖动、选中都要经这里换上新数组。
 */

/** 节点的入口；出口 id 就是连线的 source_handle */
export const HANDLE_IN = 'in';

const START_TYPE = 'start';

/** node.data：卡片按 id 从图里取配置，不经 Vue Flow 传大对象 */
export interface CanvasNodeData extends Record<string, unknown> {
  readonly nodeId: string;
}

export type CanvasNode = FlowNode<CanvasNodeData>;
export type CanvasEdge = FlowEdge;

/** 节点在画布上的样子：位置（拖动中是拖到的位置）、容器的宽高（调整中是调到的）、是否选中 */
export interface NodeView {
  readonly position: Point;
  readonly size?: Pick<NodePosition, 'width' | 'height'>;
  readonly selected: boolean;
  /**
   * 画在哪个容器里：parent_id 指向的不是图里的迭代、循环时为 null，画在主图上（同 dsl/scope.ts 的
   * containerParents）；不给时照 node.parent_id
   */
  readonly parentId?: string | null;
}

export function edgeId(edge: EdgeKey): string {
  return `${edge.source}:${handleOf(edge)}->${edge.target}`;
}

// ---------------------------------------------------------------- DSL → Vue Flow

function depthOf(node: AnyNode, byId: ReadonlyMap<string, AnyNode>): number {
  let depth = 0;
  let parent = node.parent_id ? byId.get(node.parent_id) : undefined;
  // 父子关系成环的图（手写的）最多走 byId.size 层
  while (parent && depth < byId.size) {
    depth += 1;
    parent = parent.parent_id ? byId.get(parent.parent_id) : undefined;
  }
  return depth;
}

/** 容器排在自己的子节点前面（Vue Flow 要求父节点先出现）；同一层保持原来的顺序 */
export function containersFirst(nodes: readonly AnyNode[]): AnyNode[] {
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const depth = new Map(nodes.map((node) => [node.id, depthOf(node, byId)]));
  return [...nodes].sort((a, b) => (depth.get(a.id) ?? 0) - (depth.get(b.id) ?? 0));
}

/** 一个 DSL 节点对应的 Vue Flow 节点；开始节点不能删 */
export function toCanvasNode(node: AnyNode, view: NodeView): CanvasNode {
  const flow: CanvasNode = {
    id: node.id,
    type: node.type,
    position: { x: view.position.x, y: view.position.y },
    data: { nodeId: node.id },
    selected: view.selected,
    deletable: node.type !== START_TYPE,
  };
  const parentId = view.parentId === undefined ? node.parent_id : view.parentId;
  if (parentId) {
    flow.parentId = parentId;
    flow.extent = 'parent';
  }
  if (typeof view.size?.width === 'number' && typeof view.size.height === 'number') {
    flow.width = view.size.width;
    flow.height = view.size.height;
  }
  return flow;
}

interface CachedNode {
  readonly node: AnyNode;
  readonly view: NodeView;
  readonly flow: CanvasNode;
}

/** 上一次映射的结果，按节点 id */
export type CanvasNodeCache = ReadonlyMap<string, CachedNode>;

function sameSize(a: NodeView['size'], b: NodeView['size']): boolean {
  if (!a || !b) {
    return a === b;
  }
  return (a.width ?? null) === (b.width ?? null) && (a.height ?? null) === (b.height ?? null);
}

function sameView(a: NodeView, b: NodeView): boolean {
  return (
    a.position.x === b.position.x &&
    a.position.y === b.position.y &&
    a.selected === b.selected &&
    a.parentId === b.parentId &&
    sameSize(a.size, b.size)
  );
}

/**
 * 把图里的节点映射成 Vue Flow 的节点。DSL 节点和样子都没变的沿用上次的对象：
 * Vue Flow 换上新对象时会重新量尺寸，拖动时每帧都换一次数组，只换动了的那几个。
 */
export function mapCanvasNodes(
  nodes: readonly AnyNode[],
  viewOf: (node: AnyNode) => NodeView,
  previous: CanvasNodeCache,
): { nodes: CanvasNode[]; cache: CanvasNodeCache } {
  const cache = new Map<string, CachedNode>();
  const mapped = containersFirst(nodes).map((node) => {
    const view = viewOf(node);
    const before = previous.get(node.id);
    const flow =
      before && before.node === node && sameView(before.view, view)
        ? before.flow
        : toCanvasNode(node, view);
    cache.set(node.id, { node, view, flow });
    return flow;
  });
  return { nodes: mapped, cache };
}

/** 按节点分的问题：外框上的问题标记用；整张图的问题不在里面 */
export function issuesByNode(issues: readonly Issue[]): Map<string, Issue[]> {
  const groups = new Map<string, Issue[]>();
  for (const issue of issues) {
    if (issue.node_id) {
      groups.set(issue.node_id, [...(groups.get(issue.node_id) ?? []), issue]);
    }
  }
  return groups;
}

/** 有问题的线（悬空、出口不存在、跨容器）：问题里带着这条线 */
export function faultyEdgeIds(issues: readonly Issue[]): Set<string> {
  const ids = new Set<string>();
  for (const issue of issues) {
    if (issue.edge) {
      ids.add(edgeId(issue.edge));
    }
  }
  return ids;
}

/** 图里的线；两端有节点不在图里的（悬空的线）不画，同一条线只画一次 */
export function toCanvasEdges(
  graph: Graph,
  selected: ReadonlySet<string>,
  faulty: ReadonlySet<string>,
): CanvasEdge[] {
  const nodeIds = new Set((graph.nodes ?? []).map((node) => node.id));
  const seen = new Set<string>();
  const edges: CanvasEdge[] = [];
  for (const edge of graph.edges ?? []) {
    const id = edgeId(edge);
    if (seen.has(id) || !nodeIds.has(edge.source) || !nodeIds.has(edge.target)) {
      continue;
    }
    seen.add(id);
    edges.push({
      id,
      source: edge.source,
      target: edge.target,
      sourceHandle: handleOf(edge),
      targetHandle: HANDLE_IN,
      selected: selected.has(id),
      class: faulty.has(id) ? 'is-faulty' : undefined,
    });
  }
  return edges;
}

// ---------------------------------------------------------------- Vue Flow → 操作

/** 拖动中的位置：dragging 为真的 position 变更，只改界面，不进草稿 */
export function draggingPositions(changes: Iterable<NodeChange>): Map<string, Point> {
  const positions = new Map<string, Point>();
  for (const change of changes) {
    if (change.type === 'position' && change.dragging && change.position) {
      positions.set(change.id, { x: change.position.x, y: change.position.y });
    }
  }
  return positions;
}

/** 拖动结束（以及键盘移动）的位置：一次拖动一个 nodes.move，进一条历史 */
export function moveOp(changes: Iterable<NodeChange>): GraphOp | null {
  const positions: Record<string, Point> = {};
  let moved = false;
  for (const change of changes) {
    if (change.type === 'position' && !change.dragging && change.position) {
      positions[change.id] = { x: change.position.x, y: change.position.y };
      moved = true;
    }
  }
  return moved ? { type: 'nodes.move', positions } : null;
}

/** 容器调整大小中的尺寸：resizing 为真的 dimensions 变更（NodeResizeControl 发的），只改界面，不进草稿 */
export function resizingSizes(changes: Iterable<NodeChange>): Map<string, Size> {
  const sizes = new Map<string, Size>();
  for (const change of changes) {
    if (change.type === 'dimensions' && change.resizing === true && change.dimensions) {
      sizes.set(change.id, { width: change.dimensions.width, height: change.dimensions.height });
    }
  }
  return sizes;
}

/**
 * 调整大小结束（resizing 为假的 dimensions 变更）：容器的新宽高写进 layout，一次 graph.layout，进一条历史。
 * layout 里还没有这个容器时，位置取画布上现在的（positionOf）。量尺寸发的 dimensions 不带 resizing，不管。
 */
export function resizeOp(
  graph: Graph,
  changes: Iterable<NodeChange>,
  positionOf: (nodeId: string) => Point,
): GraphOp | null {
  const layout: GraphLayout = { ...graph.layout };
  let resized = false;
  for (const change of changes) {
    if (change.type === 'dimensions' && change.resizing === false && change.dimensions) {
      const current = layout[change.id] ?? positionOf(change.id);
      const { width, height } = change.dimensions;
      layout[change.id] = { ...current, width: Math.round(width), height: Math.round(height) };
      resized = true;
    }
  }
  return resized ? { type: 'graph.layout', layout } : null;
}

/** select 变更应用到选中的集合上；没有 select 变更时原样返回 */
export function applySelection(
  current: ReadonlySet<string>,
  changes: Iterable<NodeChange | EdgeChange>,
): ReadonlySet<string> {
  let next: Set<string> | null = null;
  for (const change of changes) {
    if (change.type !== 'select') {
      continue;
    }
    next ??= new Set(current);
    if (change.selected) {
      next.add(change.id);
    } else {
      next.delete(change.id);
    }
  }
  return next ?? current;
}

/** 删除选中的节点和线：一个操作，进一条历史；开始节点不删 */
export function removeOp(
  graph: Graph,
  nodeIds: readonly string[],
  edges: readonly EdgeKey[],
): GraphOp | null {
  const removable = new Set(
    (graph.nodes ?? []).filter((node) => node.type !== START_TYPE).map((node) => node.id),
  );
  const ids = nodeIds.filter((id) => removable.has(id));
  if (ids.length > 0) {
    return { type: 'nodes.remove', nodeIds: ids, edges };
  }
  return edges.length > 0 ? { type: 'edges.remove', edges } : null;
}

/** Vue Flow 的线（或连线时的 Connection）→ DSL 的线；没写出口的是 out */
export function edgeKeyOf(edge: {
  readonly source: string;
  readonly target: string;
  readonly sourceHandle?: string | null;
}): EdgeKey {
  const source_handle = handleOf({ source_handle: edge.sourceHandle ?? '' });
  return { source: edge.source, source_handle, target: edge.target };
}

/** @connect：通过第 4.6 节的检查才连上 */
export function connectOp(graph: Graph, connection: Connection): GraphOp | null {
  if (connectionIssue(graph, connection) !== null) {
    return null;
  }
  return { type: 'edge.add', edge: edgeKeyOf(connection) };
}
