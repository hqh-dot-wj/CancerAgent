import type { EdgeChange, NodeChange } from '@xyflow/vue';
import { computed, type ComputedRef, type Ref, shallowRef, type ShallowRef } from 'vue';
import type { GraphOp } from '../dsl/graph';
import { containerParents } from '../dsl/scope';
import type { EdgeKey, Point } from '../dsl/structure';
import type { AnyNode, Graph, Issue, NodePosition } from '../dsl/types';
import { DEFAULT_CONTAINER_SIZE, DEFAULT_NODE_SIZE, fillLayout, type Size } from './layout';
import {
  applySelection,
  type CanvasEdge,
  type CanvasNode,
  type CanvasNodeCache,
  draggingPositions,
  edgeId,
  faultyEdgeIds,
  mapCanvasNodes,
  moveOp,
  type NodeView,
  resizeOp,
  resizingSizes,
  toCanvasEdges,
} from './mapping';

/**
 * 画布交给 <VueFlow> 的节点和线（受控模式）：由草稿图推导，加上只在界面上的状态——选中、拖动中的位置、
 * 调整中的容器大小、layout 里缺的节点自动摆的位置。Vue Flow 的变更在这里翻译：选中只改界面，
 * 拖动结束 emit nodes.move，调整容器大小结束 emit graph.layout。
 * 容器（M2.4）的宽高取 layout 里的，没写时用默认宽高；parent_id 指向的不是容器的节点画在主图上。
 */

export interface FlowStateOptions {
  readonly graph: Readonly<Ref<Graph>>;
  readonly issues: Readonly<Ref<readonly Issue[]>>;
  /** 容器节点（M2.4）的宽高取 layout 里的，别的节点的尺寸由内容决定 */
  readonly isContainer: (type: string) => boolean;
  readonly apply: (op: GraphOp) => void;
}

export interface FlowState {
  readonly nodes: ComputedRef<CanvasNode[]>;
  readonly edges: ComputedRef<CanvasEdge[]>;
  readonly selectedNodes: Readonly<ShallowRef<ReadonlySet<string>>>;
  /** 节点现在的位置（拖动中的不算）：layout 里的，缺的是自动摆的 */
  positionOf(nodeId: string): Point;
  onNodesChange(changes: Iterable<NodeChange>): void;
  onEdgesChange(changes: Iterable<EdgeChange>): void;
  /** 只选中这些节点（问题定位、关掉面板时为空） */
  select(nodeIds: readonly string[]): void;
  /** 选中的线，DSL 的写法 */
  selectedEdgeKeys(): EdgeKey[];
}

function endsDrag(changes: readonly NodeChange[]): boolean {
  return changes.some((change) => change.type === 'position' && !change.dragging);
}

function sizeIn(entry: NodePosition | undefined): Size | null {
  const { width, height } = entry ?? {};
  return typeof width === 'number' && typeof height === 'number' ? { width, height } : null;
}

/** 只在界面上的状态 */
interface ViewState {
  readonly selectedNodes: ShallowRef<ReadonlySet<string>>;
  readonly dragging: ShallowRef<ReadonlyMap<string, Point>>;
  readonly resizing: ShallowRef<ReadonlyMap<string, Size>>;
}

/**
 * Vue Flow 的节点变更：选中、拖动中的位置、调整中的大小只改界面；返回拖动结束（nodes.move）、
 * 调整大小结束（graph.layout）要 emit 的操作
 */
function nodeChangeOps(
  view: ViewState,
  list: readonly NodeChange[],
  graph: Graph,
  positionOf: (nodeId: string) => Point,
): GraphOp[] {
  view.selectedNodes.value = applySelection(view.selectedNodes.value, list);
  const moving = draggingPositions(list);
  if (moving.size > 0) {
    view.dragging.value = new Map([...view.dragging.value, ...moving]);
  }
  if (endsDrag(list)) {
    view.dragging.value = new Map();
  }
  const sizes = resizingSizes(list);
  if (sizes.size > 0) {
    view.resizing.value = new Map([...view.resizing.value, ...sizes]);
  }
  const resized = resizeOp(graph, list, positionOf);
  if (resized) {
    view.resizing.value = new Map();
  }
  return [moveOp(list), resized].filter((op): op is GraphOp => op !== null);
}

/** 节点的映射：没变的节点沿用上一次的对象，Vue Flow 就不会重新量它 */
function useMappedNodes(
  graph: Readonly<Ref<Graph>>,
  viewOf: (node: AnyNode) => NodeView,
): ComputedRef<CanvasNode[]> {
  let cache: CanvasNodeCache = new Map();
  return computed(() => {
    const mapped = mapCanvasNodes(graph.value.nodes ?? [], viewOf, cache);
    cache = mapped.cache;
    return mapped.nodes;
  });
}

export function useFlowState(options: FlowStateOptions): FlowState {
  const { graph, issues, isContainer, apply } = options;
  const selectedNodes = shallowRef<ReadonlySet<string>>(new Set());
  const selectedEdges = shallowRef<ReadonlySet<string>>(new Set());
  const dragging = shallowRef<ReadonlyMap<string, Point>>(new Map());
  const resizing = shallowRef<ReadonlyMap<string, Size>>(new Map());
  // 自动摆位置用默认尺寸：量到的尺寸要等节点画出来，摆的位置不能反过来依赖它
  const placed = computed(() => fillLayout(graph.value, () => DEFAULT_NODE_SIZE));
  const parents = computed(() => containerParents(graph.value));

  function positionOf(nodeId: string): Point {
    const entry = placed.value[nodeId];
    return { x: entry?.x ?? 0, y: entry?.y ?? 0 };
  }

  function containerSize(nodeId: string): Size {
    return resizing.value.get(nodeId) ?? sizeIn(placed.value[nodeId]) ?? DEFAULT_CONTAINER_SIZE;
  }

  function viewOf(node: AnyNode): NodeView {
    return {
      position: dragging.value.get(node.id) ?? positionOf(node.id),
      size: isContainer(node.type) ? containerSize(node.id) : undefined,
      selected: selectedNodes.value.has(node.id),
      parentId: parents.value.get(node.id) ?? null,
    };
  }

  const nodes = useMappedNodes(graph, viewOf);
  const faulty = computed(() => faultyEdgeIds(issues.value));
  const edges = computed(() => toCanvasEdges(graph.value, selectedEdges.value, faulty.value));

  function onNodesChange(changes: Iterable<NodeChange>): void {
    const view = { selectedNodes, dragging, resizing };
    for (const op of nodeChangeOps(view, [...changes], graph.value, positionOf)) {
      apply(op);
    }
  }

  function onEdgesChange(changes: Iterable<EdgeChange>): void {
    selectedEdges.value = applySelection(selectedEdges.value, [...changes]);
  }

  function select(nodeIds: readonly string[]): void {
    selectedNodes.value = new Set(nodeIds);
    selectedEdges.value = new Set();
  }

  function selectedEdgeKeys(): EdgeKey[] {
    return (graph.value.edges ?? []).filter((edge) => selectedEdges.value.has(edgeId(edge)));
  }

  return {
    nodes,
    edges,
    selectedNodes,
    positionOf,
    onNodesChange,
    onEdgesChange,
    select,
    selectedEdgeKeys,
  };
}
