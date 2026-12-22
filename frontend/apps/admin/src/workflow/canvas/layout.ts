import { Graph as LayoutGraph, layout as runLayout } from '@dagrejs/dagre';
import type { EdgeLabel, GraphLabel, NodeLabel } from '@dagrejs/dagre';
import type { Point } from '../dsl/structure';
import type { AnyNode, Edge, Graph, GraphLayout, NodePosition } from '../dsl/types';

/**
 * 布局（admin-agent-v1.md 第 4.8 节）：「整理」用 dagre 从左到右排，容器内部单独排、再按内容撑开容器；
 * 新节点放在哪。纯函数，节点尺寸由调用方给（Vue Flow 量到的，量不到时用 DEFAULT_NODE_SIZE）。
 */

export interface Size {
  readonly width: number;
  readonly height: number;
}

export interface Rect extends Point, Size {}

/** 网格吸附的间距，和画布的 snap-grid 一致 */
export const GRID = 16;
const DEFAULT_NODE_WIDTH = 240;
const DEFAULT_NODE_HEIGHT = 80;
/** 量不到尺寸时的节点大小（注册表里没有尺寸，所有节点共用一个） */
export const DEFAULT_NODE_SIZE: Size = { width: DEFAULT_NODE_WIDTH, height: DEFAULT_NODE_HEIGHT };
/** 同一层里节点之间、相邻两层之间的间距 */
export const NODE_GAP = 48;
export const RANK_GAP = 96;
/** 点出口的「+」新建的节点：放在源节点右侧这么远 */
export const PLACE_OFFSET_X = 280;
/** 容器的内边距、标题栏高度：内部的节点排在这之内 */
export const CONTAINER_PADDING = 32;
export const CONTAINER_HEADER = 48;

export type SizeOf = (nodeId: string) => Size;

function snap(value: number): number {
  return Math.round(value / GRID) * GRID;
}

/** 一组同在一处（主图或同一个容器里）的节点，排好后相对这组左上角的位置，和整组的大小 */
function layoutGroup(
  nodes: readonly AnyNode[],
  edges: readonly Edge[],
  sizeOf: SizeOf,
): { positions: Map<string, Point>; size: Size } {
  const graph = new LayoutGraph<GraphLabel, NodeLabel, EdgeLabel>({ multigraph: true });
  graph.setGraph({ rankdir: 'LR', nodesep: NODE_GAP, ranksep: RANK_GAP, marginx: 0, marginy: 0 });
  graph.setDefaultEdgeLabel(() => ({}));
  const ids = new Set(nodes.map((node) => node.id));
  nodes.forEach((node) => graph.setNode(node.id, { ...sizeOf(node.id) }));
  edges.forEach((edge, index) => {
    if (ids.has(edge.source) && ids.has(edge.target) && edge.source !== edge.target) {
      graph.setEdge(edge.source, edge.target, {}, String(index));
    }
  });
  runLayout(graph);
  const positions = new Map<string, Point>();
  let width = 0;
  let height = 0;
  for (const node of nodes) {
    const { x = 0, y = 0, width: w, height: h } = graph.node(node.id);
    const point = { x: snap(x - w / 2), y: snap(y - h / 2) };
    positions.set(node.id, point);
    width = Math.max(width, point.x + w);
    height = Math.max(height, point.y + h);
  }
  return { positions, size: { width, height } };
}

/** 按所在的容器分组；主图的键是空串 */
function groupByParent(nodes: readonly AnyNode[]): Map<string, AnyNode[]> {
  const groups = new Map<string, AnyNode[]>();
  for (const node of nodes) {
    const key = node.parent_id ?? '';
    groups.set(key, [...(groups.get(key) ?? []), node]);
  }
  return groups;
}

/** 容器先排里面、再排外面：按嵌套深度从深到浅 */
function containerOrder(
  groups: ReadonlyMap<string, AnyNode[]>,
  nodes: readonly AnyNode[],
): string[] {
  const parentOf = new Map(nodes.map((node) => [node.id, node.parent_id ?? '']));
  const depth = (id: string): number => {
    let level = 0;
    // 父子关系成环的图（手写的）最多走节点数那么多层
    for (let at = parentOf.get(id); at && level < nodes.length; at = parentOf.get(at)) {
      level += 1;
    }
    return level;
  };
  return [...groups.keys()].filter((key) => key !== '').sort((a, b) => depth(b) - depth(a));
}

/** 先排各容器的内部：返回内部节点相对容器的位置，和按内容撑开的容器大小 */
function layoutContainers(
  nodes: readonly AnyNode[],
  edges: readonly Edge[],
  sizeOf: SizeOf,
): { layout: GraphLayout; sizes: Map<string, Size> } {
  const groups = groupByParent(nodes);
  const sizes = new Map<string, Size>();
  const sized: SizeOf = (id) => sizes.get(id) ?? sizeOf(id);
  const layout: GraphLayout = {};
  for (const containerId of containerOrder(groups, nodes)) {
    const { positions, size } = layoutGroup(groups.get(containerId) ?? [], edges, sized);
    for (const [id, point] of positions) {
      layout[id] = { x: point.x + CONTAINER_PADDING, y: point.y + CONTAINER_HEADER };
    }
    sizes.set(containerId, {
      width: size.width + CONTAINER_PADDING * 2,
      height: size.height + CONTAINER_HEADER + CONTAINER_PADDING,
    });
  }
  return { layout, sizes };
}

/**
 * 整理：整张图重新排，返回新的 layout（一次可撤销的 graph.layout 操作）。容器内部先排，容器的宽高
 * 按内容撑开；坐标吸附到网格。
 */
export function arrangeLayout(graph: Graph, sizeOf: SizeOf): GraphLayout {
  const nodes = graph.nodes ?? [];
  const edges = graph.edges ?? [];
  const { layout, sizes } = layoutContainers(nodes, edges, sizeOf);
  const topNodes = nodes.filter((node) => !node.parent_id);
  const top = layoutGroup(topNodes, edges, (id) => sizes.get(id) ?? sizeOf(id));
  for (const [id, point] of top.positions) {
    // 空的容器没有内容可撑：沿用原来的宽高（NodeResizer 调过的）
    layout[id] = { ...point, ...keptSize(graph.layout?.[id]), ...sizes.get(id) };
  }
  return layout;
}

/** 同在一处（主图或同一个容器里）、已有位置的节点占的地方 */
function occupiedIn(
  nodes: readonly AnyNode[],
  layout: GraphLayout,
  parentId: string,
  sizeOf: SizeOf,
): Rect[] {
  return nodes
    .filter((node) => (node.parent_id ?? '') === parentId && layout[node.id])
    .map((node) => ({ x: 0, y: 0, ...layout[node.id], ...sizeOf(node.id) }));
}

/**
 * layout 里缺的节点（简单表单建的图、接口造的图）摆在哪：只显示，不进草稿。
 * 全缺时整张排一遍；缺几个时取整张排出来的位置，和已有的重叠时往下错开。
 */
export function fillLayout(graph: Graph, sizeOf: SizeOf): GraphLayout {
  const layout = graph.layout ?? {};
  const nodes = graph.nodes ?? [];
  const missing = nodes.filter((node) => !layout[node.id]);
  if (missing.length === 0) {
    return layout;
  }
  const arranged = arrangeLayout(graph, sizeOf);
  if (missing.length === nodes.length) {
    return arranged;
  }
  const filled: GraphLayout = { ...layout };
  for (const node of missing) {
    const occupied = occupiedIn(nodes, filled, node.parent_id ?? '', sizeOf);
    filled[node.id] = { ...placeAt(pointOf(arranged[node.id]), sizeOf(node.id), occupied) };
  }
  return filled;
}

function pointOf(position: NodePosition | undefined): Point {
  return { x: position?.x ?? 0, y: position?.y ?? 0 };
}

function keptSize(position: NodePosition | undefined): Partial<Size> {
  const { width, height } = position ?? {};
  return typeof width === 'number' && typeof height === 'number' ? { width, height } : {};
}

export function overlaps(a: Rect, b: Rect): boolean {
  return a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;
}

/**
 * 从 start 开始找一处空位：和已有的节点（同在一处的）重叠时，挪到压着的那几个下面再试。
 * occupied 是已有节点的位置和尺寸。
 */
export function placeAt(start: Point, size: Size, occupied: readonly Rect[]): Point {
  let point = { x: start.x, y: start.y };
  // 每次至少越过一个节点，最多挪节点数那么多次
  for (let tries = 0; tries <= occupied.length; tries += 1) {
    const candidate = { ...point, ...size };
    const hits = occupied.filter((rect) => overlaps(candidate, rect));
    if (hits.length === 0) {
      break;
    }
    const bottom = Math.max(...hits.map((rect) => rect.y + rect.height));
    point = { x: point.x, y: Math.ceil((bottom + NODE_GAP) / GRID) * GRID };
  }
  return point;
}

/** 出口的「+」新建的节点：放在源节点右侧 PLACE_OFFSET_X，重叠时往下错开 */
export function placeBeside(source: Point, size: Size, occupied: readonly Rect[]): Point {
  return placeAt({ x: source.x + PLACE_OFFSET_X, y: source.y }, size, occupied);
}

/** 节点库放下的位置：节点的中心落在 point 上，吸附到网格 */
export function centeredAt(point: Point, size: Size): Point {
  return { x: snap(point.x - size.width / 2), y: snap(point.y - size.height / 2) };
}
