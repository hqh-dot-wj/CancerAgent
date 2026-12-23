import { findNode, type GraphOp } from '../dsl/graph';
import { nodeIdFor } from '../dsl/ids';
import { CONTAINER_TYPES } from '../dsl/nodeIo';
import { containerOf, placementIssue, type Point } from '../dsl/structure';
import type { AnyNode, Graph, NodePosition } from '../dsl/types';
import type { AnyNodeSpec } from '../nodes/spec';
import {
  centeredAt,
  CONTAINER_HEADER,
  CONTAINER_PADDING,
  DEFAULT_CONTAINER_SIZE,
  DEFAULT_NODE_SIZE,
  GRID,
  placeAt,
  placeBeside,
  type Rect,
  type Size,
  type SizeOf,
} from './layout';

/**
 * 新建、复制节点的操作（admin-agent-v1.md 第 4.8、4.9 节的放置规则）。纯函数：节点现在的位置、尺寸由画布给。
 * 新节点的 id 用 dsl/ids.ts 的 nodeIdFor，配置用登记项的 newConfig（没给时用 defaultConfig）；新建的容器带上
 * 默认宽高。
 * 往容器里放（body 出口、容器里节点的出口、选中容器时的节点库）：位置相对容器，不能放进容器的
 * （dsl/structure.ts 的 placementIssue）不建。
 */

/** 容器的出口：连向容器内部的第一个节点（M2.4） */
export const HANDLE_BODY = 'body';
/** 复制出来的节点错开这么远 */
export const DUPLICATE_OFFSET = GRID * 2;
/** 容器里第一个空位从这里找起 */
const CONTAINER_START: Point = { x: CONTAINER_PADDING, y: CONTAINER_HEADER };

/** 画布上节点现在的位置（拖动中的不算）和尺寸 */
export interface Placement {
  readonly positionOf: (nodeId: string) => Point;
  readonly sizeOf: SizeOf;
}

/** 新节点：标题空着（显示类型名），配置是登记项给新节点的配置 */
export function createNode(graph: Graph, spec: AnyNodeSpec, parentId: string | null): AnyNode {
  const context = { kind: graph.kind };
  const node = {
    id: nodeIdFor(graph, spec),
    type: spec.type,
    title: '',
    parent_id: parentId,
    error_policy: null,
    config: spec.newConfig?.(context) ?? spec.defaultConfig(context),
  };
  // spec 是各类型登记项的并集，拼出来的节点 TS 对不上是哪一种；type 和 config 出自同一个登记项
  return node as AnyNode;
}

/** 新节点占多大：容器用默认宽高，别的用默认尺寸 */
function sizeFor(spec: AnyNodeSpec): Size {
  return spec.container ? DEFAULT_CONTAINER_SIZE : DEFAULT_NODE_SIZE;
}

/** 写进 layout 的位置：容器连同宽高一起写（NodeResizer 调的就是它们） */
function positionFor(point: Point, spec: AnyNodeSpec): NodePosition {
  const base = { x: point.x, y: point.y };
  return spec.container ? { ...base, ...DEFAULT_CONTAINER_SIZE } : base;
}

function occupiedIn(graph: Graph, parentId: string | null, placement: Placement): Rect[] {
  return (graph.nodes ?? [])
    .filter((node) => containerOf(graph, node) === parentId)
    .map((node) => ({ ...placement.positionOf(node.id), ...placement.sizeOf(node.id) }));
}

/** 新节点接在哪个节点的哪个出口后面 */
export interface Outlet {
  readonly source: AnyNode;
  readonly outletId: string;
}

/** 这个出口的「+」建的节点放进哪个容器：容器的 body 出口是容器自己，容器里的节点是它所在的容器 */
export function outletContainer(graph: Graph, source: AnyNode, outletId: string): string | null {
  if (outletId === HANDLE_BODY && CONTAINER_TYPES.has(source.type)) {
    return source.id;
  }
  return containerOf(graph, source);
}

/**
 * 出口的「+」：新节点接在出口后面，放在源节点右侧 280px，重叠时往下错开。
 * 容器的 body 出口（M2.4）：新节点放进容器里，从容器的左上角开始找空位。放不进容器的不建（null）。
 */
export function insertAfterOp(
  graph: Graph,
  { source, outletId }: Outlet,
  spec: AnyNodeSpec,
  placement: Placement,
): GraphOp | null {
  const parentId = outletContainer(graph, source, outletId);
  if (placementIssue(graph, spec.type, parentId) !== null) {
    return null;
  }
  const node = createNode(graph, spec, parentId);
  const occupied = occupiedIn(graph, parentId, placement);
  const position =
    parentId === source.id
      ? placeAt(CONTAINER_START, sizeFor(spec), occupied)
      : placeBeside(placement.positionOf(source.id), sizeFor(spec), occupied);
  const edge = { source: source.id, source_handle: outletId, target: node.id };
  return { type: 'node.add', node, position: positionFor(position, spec), edge };
}

/**
 * 节点库：拖进来的放在松手处（avoidOverlap 为假）；点一下加的放在视野中央，和已有的重叠时往下错开。
 * position 是节点左上角在画布上的坐标。
 */
export function insertAtOp(
  graph: Graph,
  spec: AnyNodeSpec,
  position: Point,
  placement: Placement | null,
): GraphOp {
  const node = createNode(graph, spec, null);
  const placed = placement
    ? placeAt(position, sizeFor(spec), occupiedIn(graph, null, placement))
    : position;
  return { type: 'node.add', node, position: positionFor(placed, spec) };
}

/** 往容器里放：point 是松手处相对容器的坐标，点一下加的没有 */
export interface ContainerTarget {
  readonly containerId: string;
  readonly point: Point | null;
}

function inside(point: Point, size: Size): boolean {
  return point.x >= 0 && point.y >= 0 && point.x <= size.width && point.y <= size.height;
}

/**
 * 选中容器时的节点库（第 4.9 节）：新节点放进这个容器。拖进来、松手处在容器里的，中心落在松手处
 * （不压住标题栏）；点一下加的，或松手处在容器外的，从容器的左上角开始找空位。放不进容器的不建（null）。
 */
export function insertIntoOp(
  graph: Graph,
  spec: AnyNodeSpec,
  target: ContainerTarget,
  placement: Placement,
): GraphOp | null {
  const { containerId, point } = target;
  if (placementIssue(graph, spec.type, containerId) !== null) {
    return null;
  }
  const node = createNode(graph, spec, containerId);
  const size = sizeFor(spec);
  const dropped = point && inside(point, placement.sizeOf(containerId)) ? point : null;
  const centred = dropped ? centeredAt(dropped, size) : null;
  const position = centred
    ? { x: Math.max(centred.x, CONTAINER_PADDING), y: Math.max(centred.y, CONTAINER_HEADER) }
    : placeAt(CONTAINER_START, size, occupiedIn(graph, containerId, placement));
  return { type: 'node.add', node, position: positionFor(position, spec) };
}

/**
 * 节点库往哪个容器里加：只选中了一个节点，它是容器，或者在容器里（接着往同一个容器里加）；
 * 别的情况为 null，加在主图上。
 */
export function selectedContainer(graph: Graph, selected: ReadonlySet<string>): string | null {
  if (selected.size !== 1) {
    return null;
  }
  const [nodeId] = selected;
  const node = nodeId === undefined ? undefined : findNode(graph, nodeId);
  if (!node) {
    return null;
  }
  return CONTAINER_TYPES.has(node.type) ? node.id : containerOf(graph, node);
}

/** 复制：新 id，配置原样，错开一点放 */
export function duplicateOp(
  graph: Graph,
  node: AnyNode,
  spec: AnyNodeSpec,
  placement: Placement,
): GraphOp {
  const origin = placement.positionOf(node.id);
  return {
    type: 'node.duplicate',
    nodeId: node.id,
    newId: nodeIdFor(graph, spec),
    position: { x: origin.x + DUPLICATE_OFFSET, y: origin.y + DUPLICATE_OFFSET },
  };
}
