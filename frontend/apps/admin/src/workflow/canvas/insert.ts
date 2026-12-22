import type { GraphOp } from '../dsl/graph';
import { nodeIdFor } from '../dsl/ids';
import type { Point } from '../dsl/structure';
import type { AnyNode, Graph } from '../dsl/types';
import type { AnyNodeSpec } from '../nodes/spec';
import {
  CONTAINER_HEADER,
  CONTAINER_PADDING,
  DEFAULT_NODE_SIZE,
  GRID,
  placeAt,
  placeBeside,
  type Rect,
  type SizeOf,
} from './layout';

/**
 * 新建、复制节点的操作（admin-agent-v1.md 第 4.8 节的放置规则）。纯函数：节点现在的位置、尺寸由画布给。
 * 新节点的 id 用 dsl/ids.ts 的 nodeIdFor，配置用登记项的 defaultConfig。
 */

/** 容器的出口：连向容器内部的第一个节点（M2.4） */
export const HANDLE_BODY = 'body';
/** 复制出来的节点错开这么远 */
export const DUPLICATE_OFFSET = GRID * 2;

/** 画布上节点现在的位置（拖动中的不算）和尺寸 */
export interface Placement {
  readonly positionOf: (nodeId: string) => Point;
  readonly sizeOf: SizeOf;
}

/** 新节点：标题空着（显示类型名），配置是登记项的默认配置 */
export function createNode(graph: Graph, spec: AnyNodeSpec, parentId: string | null): AnyNode {
  const node = {
    id: nodeIdFor(graph, spec),
    type: spec.type,
    title: '',
    parent_id: parentId,
    error_policy: null,
    config: spec.defaultConfig({ kind: graph.kind }),
  };
  // spec 是各类型登记项的并集，拼出来的节点 TS 对不上是哪一种；type 和 config 出自同一个登记项
  return node as AnyNode;
}

function occupiedIn(graph: Graph, parentId: string | null, placement: Placement): Rect[] {
  return (graph.nodes ?? [])
    .filter((node) => (node.parent_id ?? null) === parentId)
    .map((node) => ({ ...placement.positionOf(node.id), ...placement.sizeOf(node.id) }));
}

/** 新节点接在哪个节点的哪个出口后面 */
export interface Outlet {
  readonly source: AnyNode;
  readonly outletId: string;
}

/**
 * 出口的「+」：新节点接在出口后面，放在源节点右侧 280px，重叠时往下错开。
 * 容器的 body 出口（M2.4）：新节点放进容器里，从容器的左上角开始找空位。
 */
export function insertAfterOp(
  graph: Graph,
  { source, outletId }: Outlet,
  spec: AnyNodeSpec,
  placement: Placement,
): GraphOp {
  const inside = outletId === HANDLE_BODY;
  const parentId = inside ? source.id : (source.parent_id ?? null);
  const node = createNode(graph, spec, parentId);
  const occupied = occupiedIn(graph, parentId, placement);
  const position = inside
    ? placeAt({ x: CONTAINER_PADDING, y: CONTAINER_HEADER }, DEFAULT_NODE_SIZE, occupied)
    : placeBeside(placement.positionOf(source.id), DEFAULT_NODE_SIZE, occupied);
  const edge = { source: source.id, source_handle: outletId, target: node.id };
  return { type: 'node.add', node, position, edge };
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
    ? placeAt(position, DEFAULT_NODE_SIZE, occupiedIn(graph, null, placement))
    : position;
  return { type: 'node.add', node, position: { x: placed.x, y: placed.y } };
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
