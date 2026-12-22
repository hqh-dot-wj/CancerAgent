import type { Connection, VueFlowInstance } from '@xyflow/vue';
import type { Ref } from 'vue';
import { findNode, type GraphOp } from '../dsl/graph';
import type { EdgeKey, Point } from '../dsl/structure';
import type { Graph, NodeType } from '../dsl/types';
import type { NodeRegistry } from '../nodes/registry';
import { duplicateOp, insertAfterOp, insertAtOp, insertIntoOp, type Placement } from './insert';
import { arrangeLayout, centeredAt, DEFAULT_NODE_SIZE, type Size } from './layout';
import { connectOp, removeOp } from './mapping';
import type { FlowState } from './useFlowState';

/**
 * 画布上的结构操作：「+」和节点库新建、复制、删除、连线、整理。每个都是一次 emit('apply', op)，进一条历史。
 * 只读时什么都不做。节点尺寸取 Vue Flow 量到的（measured），量不到时用默认尺寸。
 * 新建、复制返回新节点的 id，画布选中它、打开配置面板。选中容器时节点库往容器里加（insertInto，M2.4）。
 */

export interface CanvasEditingOptions {
  readonly graph: Readonly<Ref<Graph>>;
  readonly registry: NodeRegistry;
  readonly flow: Pick<VueFlowInstance, 'getInternalNode'>;
  readonly state: Pick<FlowState, 'positionOf'>;
  readonly editable: Readonly<Ref<boolean>>;
  readonly apply: (op: GraphOp) => void;
}

export interface CanvasEditing {
  insertAfter(nodeId: string, outletId: string, type: NodeType): string | null;
  /** 节点库：中心落在 point（画布坐标）；avoidOverlap 时和已有的重叠就往下错开。type 没登记时不建 */
  insertAt(type: string, point: Point, avoidOverlap: boolean): string | null;
  /** 节点库往容器里加：point 是松手处（画布坐标），点一下加的为 null；放不进容器的不建 */
  insertInto(containerId: string, type: string, point: Point | null): string | null;
  duplicate(nodeId: string): string | null;
  remove(nodeIds: readonly string[], edges?: readonly EdgeKey[]): void;
  connect(connection: Connection): void;
  arrange(): void;
}

/** 新建、复制出来的节点 id */
function createdId(op: GraphOp): string | null {
  if (op.type === 'node.add') {
    return op.node.id;
  }
  return op.type === 'node.duplicate' ? op.newId : null;
}

export function useCanvasEditing(options: CanvasEditingOptions): CanvasEditing {
  const { graph, registry, flow, state, editable, apply } = options;

  function sizeOf(nodeId: string): Size {
    const measured = flow.getInternalNode(nodeId)?.measured;
    const { width, height } = measured ?? {};
    return width && height ? { width, height } : DEFAULT_NODE_SIZE;
  }

  const placement: Placement = { positionOf: (id) => state.positionOf(id), sizeOf };

  function run(op: GraphOp | null): string | null {
    if (!op || !editable.value) {
      return null;
    }
    apply(op);
    return createdId(op);
  }

  function insertAfter(nodeId: string, outletId: string, type: NodeType): string | null {
    const source = findNode(graph.value, nodeId);
    const spec = registry.lookup(type);
    return source && spec
      ? run(insertAfterOp(graph.value, { source, outletId }, spec, placement))
      : null;
  }

  function insertAt(type: string, point: Point, avoidOverlap: boolean): string | null {
    const spec = registry.lookup(type);
    if (!spec) {
      return null;
    }
    const position = centeredAt(point, DEFAULT_NODE_SIZE);
    return run(insertAtOp(graph.value, spec, position, avoidOverlap ? placement : null));
  }

  function insertInto(containerId: string, type: string, point: Point | null): string | null {
    const spec = registry.lookup(type);
    if (!spec || !findNode(graph.value, containerId)) {
      return null;
    }
    // 容器在主图上（不能嵌套），它的位置就是画布坐标
    const origin = state.positionOf(containerId);
    const relative = point ? { x: point.x - origin.x, y: point.y - origin.y } : null;
    return run(insertIntoOp(graph.value, spec, { containerId, point: relative }, placement));
  }

  function duplicate(nodeId: string): string | null {
    const node = findNode(graph.value, nodeId);
    const spec = node ? registry.lookup(node.type) : undefined;
    return node && spec ? run(duplicateOp(graph.value, node, spec, placement)) : null;
  }

  return {
    insertAfter,
    insertAt,
    insertInto,
    duplicate,
    remove: (nodeIds, edges = []) => void run(removeOp(graph.value, nodeIds, edges)),
    connect: (connection) => void run(connectOp(graph.value, connection)),
    arrange: () => void run({ type: 'graph.layout', layout: arrangeLayout(graph.value, sizeOf) }),
  };
}
