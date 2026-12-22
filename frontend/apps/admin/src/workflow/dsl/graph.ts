import type { AnyNode, ConversationVariable, Graph, GraphLimits } from './types';

/**
 * 对草稿图的修改操作（admin-agent-v1.md 第 4.2 节）。编辑器的 apply(op) 只收这些：表单、画布、
 * 配置面板都把用户的修改翻译成操作，不直接改图。这里是 M2.1 表单用到的几种，M2.2 的画布再往联合里加。
 */

/** 节点 config 里的路径，如 ['model', 'model_or_route']、['knowledge', 'kb_ids'] */
export type ConfigPath = readonly (string | number)[];

export type GraphOp =
  /** 改节点 config 里的一个字段；value 为 undefined 时删掉这个键，路径上缺的对象自动补上 */
  | {
      readonly type: 'node.config';
      readonly nodeId: string;
      readonly path: ConfigPath;
      readonly value: unknown;
    }
  | { readonly type: 'node.title'; readonly nodeId: string; readonly title: string }
  /** 整次运行的上限；null 表示用平台默认值 */
  | {
      readonly type: 'graph.limits';
      readonly name: keyof GraphLimits;
      readonly value: number | null;
    }
  | {
      readonly type: 'graph.conversationVariables';
      readonly value: readonly ConversationVariable[];
    };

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

/** 操作改的字段：自动保存记 staleFields、历史合并同一字段的连续输入都按它 */
export function opField(op: GraphOp): OpField {
  switch (op.type) {
    case 'node.config':
      return { nodeId: op.nodeId, path: configPointer(op.path) };
    case 'node.title':
      return { nodeId: op.nodeId, path: '/title' };
    case 'graph.limits':
      return { nodeId: null, path: jsonPointer(['limits', op.name]) };
    case 'graph.conversationVariables':
      return { nodeId: null, path: '/conversation_variables' };
  }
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

function withConfig(node: AnyNode, path: ConfigPath, value: unknown): AnyNode {
  const config = setIn(node.config, path, value);
  // config 的类型随 type 变，按路径写出来的值由服务端校验
  return config === node.config ? node : ({ ...node, config } as AnyNode);
}

function withTitle(node: AnyNode, title: string): AnyNode {
  return node.title === title ? node : { ...node, title };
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

/** 执行一个操作，返回新图：不可变更新，没变的节点沿用旧对象；节点不存在时原样返回 */
export function applyOp(graph: Graph, op: GraphOp): Graph {
  switch (op.type) {
    case 'node.config':
      return updateNode(graph, op.nodeId, (node) => withConfig(node, op.path, op.value));
    case 'node.title':
      return updateNode(graph, op.nodeId, (node) => withTitle(node, op.title));
    case 'graph.limits':
      return withLimit(graph, op.name, op.value);
    case 'graph.conversationVariables':
      return withConversationVariables(graph, op.value);
  }
}
