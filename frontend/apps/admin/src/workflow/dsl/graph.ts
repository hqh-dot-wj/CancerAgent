import {
  addEdge,
  addNode,
  dropStaleOutletEdges,
  duplicateNode,
  type EdgeKey,
  moveNodes,
  neighborsOf,
  type Point,
  removedNodeIds,
  removeEdges,
  removeNodes,
  setLayout,
} from './structure';
import type {
  AnyNode,
  ConversationVariable,
  Graph,
  GraphLayout,
  GraphLimits,
  NodePosition,
} from './types';

/**
 * 对草稿图的修改操作（admin-agent-v1.md 第 4.2 节）。编辑器的 apply(op) 只收这些：表单、画布、
 * 配置面板都把用户的修改翻译成操作，不直接改图。改字段的几种是 M2.1 表单用的，结构操作是 M2.2 画布的
 * （实现在 structure.ts）。
 */

/** 节点 config 里的路径，如 ['model', 'model_or_route']、['knowledge', 'kb_ids'] */
export type ConfigPath = readonly (string | number)[];

/** config 里一个字段的新值；value 为 undefined 时删掉这个键，路径上缺的对象自动补上 */
export interface ConfigEdit {
  readonly path: ConfigPath;
  readonly value: unknown;
}

export type GraphOp =
  /**
   * 改节点 config 里的一个字段。also 是必须在同一步里一起改的其他字段（选第一个技能时的 harness）：
   * 一条历史，撤销一次全部还原；历史仍按 path 这个字段合并
   */
  | ({
      readonly type: 'node.config';
      readonly nodeId: string;
      readonly also?: readonly ConfigEdit[];
    } & ConfigEdit)
  | { readonly type: 'node.title'; readonly nodeId: string; readonly title: string }
  /**
   * 改节点的错误策略（M2.4，admin-agent-v1.md 第 4.10 节）：path 是 error_policy 里的路径，为空时整份替换，
   * null 是去掉。
   * 不再走失败分支时，error 出口连出的线在同一个操作里删掉（一条历史，撤销时一起回来）
   */
  | {
      readonly type: 'node.errorPolicy';
      readonly nodeId: string;
      readonly path: ConfigPath;
      readonly value: unknown;
    }
  /** 整次运行的上限；null 表示用平台默认值 */
  | {
      readonly type: 'graph.limits';
      readonly name: keyof GraphLimits;
      readonly value: number | null;
    }
  | {
      readonly type: 'graph.conversationVariables';
      readonly value: readonly ConversationVariable[];
    }
  /** 新建节点（节点库、出口的「+」）；带 edge 时同时连上 */
  | {
      readonly type: 'node.add';
      readonly node: AnyNode;
      readonly position: NodePosition;
      readonly edge?: EdgeKey;
    }
  /** 复制节点；newId 由调用方按登记项取 */
  | {
      readonly type: 'node.duplicate';
      readonly nodeId: string;
      readonly newId: string;
      readonly position: Point;
    }
  /** 删节点，一并删相连的线；edges 是同时选中的其余连线 */
  | {
      readonly type: 'nodes.remove';
      readonly nodeIds: readonly string[];
      readonly edges?: readonly EdgeKey[];
    }
  /** 拖动结束时的新位置 */
  | { readonly type: 'nodes.move'; readonly positions: Readonly<Record<string, Point>> }
  | { readonly type: 'edge.add'; readonly edge: EdgeKey }
  | { readonly type: 'edges.remove'; readonly edges: readonly EdgeKey[] }
  /** 整理布局 */
  | { readonly type: 'graph.layout'; readonly layout: GraphLayout };

/** 一个操作改的是哪个字段：节点 id（整张图的字段为 null）和 JSON Pointer，和 Issue 的 node_id、path 对应 */
export interface OpField {
  readonly nodeId: string | null;
  readonly path: string;
}

type Container = Record<string, unknown> | unknown[];

// ---------------------------------------------------------------- 查询

/** id 对应的节点；保存草稿时已拒绝重复的 id，万一重复取第一个（同后端） */
export function findNode(graph: Graph | null | undefined, nodeId: string): AnyNode | undefined {
  return graph?.nodes?.find((node) => node.id === nodeId);
}

/** JSON Pointer（RFC 6901）：每段里的 ~ 写成 ~0、/ 写成 ~1 */
export function jsonPointer(segments: readonly (string | number)[]): string {
  return segments
    .map((segment) => `/${String(segment).replaceAll('~', '~0').replaceAll('/', '~1')}`)
    .join('');
}

/** 节点 config 里的字段在问题里的 path，如 ['knowledge', 'kb_ids'] → /config/knowledge/kb_ids */
export function configPointer(path: ConfigPath): string {
  return jsonPointer(['config', ...path]);
}

/**
 * 改字段的操作改的是哪个字段：历史合并同一字段的连续输入按它。结构操作（新建、删除、连线、拖动、整理）
 * 不对应字段，为 null，每次一步。
 */
export function opField(op: GraphOp): OpField | null {
  switch (op.type) {
    case 'node.config':
      return { nodeId: op.nodeId, path: configPointer(op.path) };
    case 'node.title':
      return { nodeId: op.nodeId, path: '/title' };
    case 'node.errorPolicy':
      return { nodeId: op.nodeId, path: jsonPointer(['error_policy', ...op.path]) };
    case 'graph.limits':
      return { nodeId: null, path: jsonPointer(['limits', op.name]) };
    case 'graph.conversationVariables':
      return { nodeId: null, path: '/conversation_variables' };
    default:
      return null;
  }
}

/** 线两端的节点 */
function edgeEnds(edges: readonly EdgeKey[]): string[] {
  return edges.flatMap((edge) => [edge.source, edge.target]);
}

/** 结构操作牵动的节点：它们的问题（悬空、到不了结束、出口没连……）在保存前都不作数 */
function touchedNodes(graph: Graph, op: GraphOp): string[] {
  switch (op.type) {
    case 'node.add':
      return [op.node.id, ...edgeEnds(op.edge ? [op.edge] : [])];
    case 'node.duplicate':
      return [op.newId];
    case 'nodes.remove': {
      const removed = removedNodeIds(graph, op.nodeIds);
      return [...removed, ...neighborsOf(graph, removed), ...edgeEnds(op.edges ?? [])];
    }
    case 'edge.add':
      return edgeEnds([op.edge]);
    case 'edges.remove':
      return edgeEnds(op.edges);
    default:
      // 拖动、整理只改位置，和问题无关
      return [];
  }
}

/** 同一步里一起改的其他字段 */
function alsoFields(op: GraphOp): OpField[] {
  if (op.type !== 'node.config') {
    return [];
  }
  return (op.also ?? []).map((edit) => ({ nodeId: op.nodeId, path: configPointer(edit.path) }));
}

/**
 * 操作改动的字段，自动保存前这些字段的问题先灰显（editor 的 staleFields）。改字段的操作是那个字段
 * （和同一步里一起改的）；结构操作是牵动的节点整个（path 为空串：这个节点的问题都灰显）。
 * graph 是改之前的图。
 */
export function touchedFields(graph: Graph, op: GraphOp): OpField[] {
  const field = opField(op);
  if (field) {
    return [field, ...alsoFields(op)];
  }
  return [...new Set(touchedNodes(graph, op))].map((nodeId) => ({ nodeId, path: '' }));
}

// ---------------------------------------------------------------- 不可变更新

function isContainer(value: unknown): value is Container {
  return typeof value === 'object' && value !== null;
}

function readKey(base: Container, key: string | number): unknown {
  return Array.isArray(base) ? base[Number(key)] : base[key];
}

function hasKey(base: Container, key: string | number): boolean {
  return Array.isArray(base) ? Number(key) < base.length : Object.hasOwn(base, key);
}

/** 复制一层再写；数组里写 undefined 是删掉这一项，对象里是删掉这个键 */
function writeKey(base: Container, key: string | number, value: unknown): Container {
  if (Array.isArray(base)) {
    const index = Number(key);
    if (value === undefined) {
      return base.filter((_, position) => position !== index);
    }
    const copy = [...base];
    copy[index] = value;
    return copy;
  }
  const copy = { ...base };
  if (value === undefined) {
    delete copy[key];
  } else {
    copy[key] = value;
  }
  return copy;
}

/**
 * 不可变地把 path 处写成 value：只复制路径上的对象，值没变时原样返回 target。
 * 路径上缺的（或为 null 的）对象自动补上，下一段是数字时补数组；value 为 undefined 时删掉。
 */
export function setIn(target: unknown, path: ConfigPath, value: unknown): unknown {
  const [head, ...rest] = path;
  if (head === undefined) {
    return value;
  }
  const base: Container = isContainer(target) ? target : typeof head === 'number' ? [] : {};
  const current = readKey(base, head);
  const next = setIn(current, rest, value);
  if (Object.is(next, current) && (next !== undefined || !hasKey(base, head))) {
    return target;
  }
  return writeKey(base, head, next);
}

/** 换掉一个节点，其余节点沿用旧对象；节点不存在或没变时原样返回 */
function updateNode(graph: Graph, nodeId: string, update: (node: AnyNode) => AnyNode): Graph {
  const nodes = graph.nodes ?? [];
  const index = nodes.findIndex((node) => node.id === nodeId);
  const node = nodes[index];
  if (node === undefined) {
    return graph;
  }
  const next = update(node);
  if (next === node) {
    return graph;
  }
  return { ...graph, nodes: nodes.map((item, position) => (position === index ? next : item)) };
}

function withConfig(node: AnyNode, { path, value }: ConfigEdit): AnyNode {
  const config = setIn(node.config, path, value);
  // config 的类型随 type 变，按路径写出来的值由服务端校验
  return config === node.config ? node : ({ ...node, config } as AnyNode);
}

function withTitle(node: AnyNode, title: string): AnyNode {
  return node.title === title ? node : { ...node, title };
}

function withErrorPolicy(node: AnyNode, path: ConfigPath, value: unknown): AnyNode {
  const current = node.error_policy ?? null;
  const policy = setIn(current, path, value);
  // 按路径写出来的错误策略由服务端校验（agent-v1.md 第 2.8、28.1 节）
  return policy === current ? node : ({ ...node, error_policy: policy } as AnyNode);
}

function withLimit(graph: Graph, name: keyof GraphLimits, value: number | null): Graph {
  const limits = graph.limits ?? {};
  return Object.is(limits[name], value)
    ? graph
    : { ...graph, limits: { ...limits, [name]: value } };
}

function withConversationVariables(graph: Graph, value: readonly ConversationVariable[]): Graph {
  const current = graph.conversation_variables ?? [];
  const same = current.length === value.length && value.every((item, i) => item === current[i]);
  return same ? graph : { ...graph, conversation_variables: [...value] };
}

type OpOf<T extends GraphOp['type']> = Extract<GraphOp, { readonly type: T }>;

/** 每种操作的执行；用表而不是 switch：操作种类多，switch 的分支数超过复杂度上限 */
const OP_HANDLERS: { readonly [T in GraphOp['type']]: (graph: Graph, op: OpOf<T>) => Graph } = {
  'node.config': (graph, op) => {
    const edits: readonly ConfigEdit[] = [op, ...(op.also ?? [])];
    const next = updateNode(graph, op.nodeId, (node) => edits.reduce(withConfig, node));
    // 出口随配置变了（删了条件、类别）：从删掉的出口连出的线同一步删掉
    return next === graph ? graph : dropStaleOutletEdges(next, op.nodeId);
  },
  'node.title': (graph, op) => updateNode(graph, op.nodeId, (node) => withTitle(node, op.title)),
  'node.errorPolicy': (graph, op) => {
    const next = updateNode(graph, op.nodeId, (node) => withErrorPolicy(node, op.path, op.value));
    // 不再走失败分支：error 出口连出的线同一步删掉
    return next === graph ? graph : dropStaleOutletEdges(next, op.nodeId);
  },
  'graph.limits': (graph, op) => withLimit(graph, op.name, op.value),
  'graph.conversationVariables': (graph, op) => withConversationVariables(graph, op.value),
  'node.add': (graph, op) => addNode(graph, op.node, op.position, op.edge),
  'node.duplicate': (graph, op) => duplicateNode(graph, op.nodeId, op.newId, op.position),
  'nodes.remove': (graph, op) => removeNodes(graph, op.nodeIds, op.edges),
  'nodes.move': (graph, op) => moveNodes(graph, op.positions),
  'edge.add': (graph, op) => addEdge(graph, op.edge),
  'edges.remove': (graph, op) => removeEdges(graph, op.edges),
  'graph.layout': (graph, op) => setLayout(graph, op.layout),
};

/** 执行一个操作，返回新图：不可变更新，没变的节点沿用旧对象；什么都没变（节点不存在等）时原样返回 */
export function applyOp(graph: Graph, op: GraphOp): Graph {
  // 表按 type 取出的就是这种操作的执行函数
  const handler = OP_HANDLERS[op.type] as (graph: Graph, op: GraphOp) => Graph;
  return handler(graph, op);
}
