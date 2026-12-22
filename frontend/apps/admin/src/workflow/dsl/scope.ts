import { ERROR_POLICY_TYPES, HANDLE_ERROR, type NodeOutput, nodeOutputs } from './nodeIo';
import type { AgentKind, AnyNode, Graph, VarType } from './types';

/**
 * 某个位置能引用哪些变量（admin-agent-v1.md 第 4.5 节「变量选择器」）。规则和后端发布校验一致：
 * 后端是 app/agent/dsl/scope.py 的 available_variables，两边都跑 docs/api/dsl-fixtures/ 的共用样例。
 *
 * - 顺序固定：sys、conv（只有对话型）、start，然后按节点 id（码点序）列上游节点的输出；
 * - 上游沿连线反向求，不看出口名，有一端不在图里的线不算；节点不是自己的上游；
 * - start 是命名空间：除开始节点自己以外都能用，不要求连通；
 * - 名字为空的声明不算；同一个命名空间里重名的只留第一个；
 * - 失败分支的 error_code、error_message：节点 error 出口走得到的下游都能用，经其他出口也走得到的同样算
 *   （agent-v1.md 第 13.2 节；运行时没走 error 时读到 null，同读没跑到的节点的输出）。
 * 节点的输出按 nodeIo.ts 算，不经注册表：图里还没开放的节点类型也照样有输出。
 */

/** 变量的来源，决定变量选择器里的分组；container 是容器提供的 item、index 和循环变量（M2.4） */
export type VariableSource = 'sys' | 'conv' | 'start' | 'node' | 'container';

/** 一个能引用的变量，字段和后端的 ScopeVariable 一一对应 */
export interface ScopeVariable {
  /** sys、conv、start 或节点 id */
  readonly namespace: string;
  readonly name: string;
  /** 推不出类型时为 null，比如结束节点那种「同所引用的变量」 */
  readonly type: VarType | null;
  /** 只有 sys 可信（agent-v1.md 第 2.5 节）：系统提示词这类位置只能用可信变量 */
  readonly trusted: boolean;
  readonly source: VariableSource;
}

const NS_SYS = 'sys';
const NS_CONV = 'conv';
const NS_START = 'start';
// 这些 id 是变量的命名空间，普通节点用了它们（校验报错）也不进作用域
const NAMESPACE_IDS: ReadonlySet<string> = new Set([NS_SYS, NS_CONV, NS_START]);

/** 系统变量（agent-v1.md 第 2.5 节），顺序同后端的 SYS_VARIABLES */
export const SYS_VARIABLES: readonly (readonly [string, VarType])[] = [
  ['user_id', 'string'],
  ['user_name', 'string'],
  ['department_names', 'array[string]'],
  ['agent_id', 'string'],
  ['run_id', 'string'],
  ['conversation_id', 'string'],
  ['today', 'string'],
  ['now', 'string'],
];

/** 选了失败分支时，error 出口那一侧多出的两个输出（agent-v1.md 第 2.8 节） */
export const FAILURE_OUTPUTS: readonly NodeOutput[] = [
  { name: 'error_code', type: 'string' },
  { name: 'error_message', type: 'string' },
];

/** 一个命名空间（节点 id）和它的变量；排序后拼在 sys、conv、start 之后 */
type Group = readonly [string, readonly ScopeVariable[]];

interface Links {
  readonly successors: ReadonlyMap<string, ReadonlySet<string>>;
  readonly predecessors: ReadonlyMap<string, ReadonlySet<string>>;
}

type KnownTypes = ReadonlyMap<string, VarType | null>;

const SYS_SCOPE: readonly ScopeVariable[] = SYS_VARIABLES.map(([name, type]) => ({
  namespace: NS_SYS,
  name,
  type,
  trusted: true,
  source: 'sys',
}));

function keyOf(namespace: string, name: string): string {
  return JSON.stringify([namespace, name]);
}

function variable(namespace: string, item: NodeOutput, source: VariableSource): ScopeVariable {
  return { namespace, name: item.name, type: item.type, trusted: false, source };
}

// ---------------------------------------------------------------- 图的结构

/** id → 节点，按图里的顺序；万一 id 重复，留第一个 */
function nodesById(graph: Graph): Map<string, AnyNode> {
  const found = new Map<string, AnyNode>();
  for (const node of graph.nodes ?? []) {
    if (!found.has(node.id)) {
      found.set(node.id, node);
    }
  }
  return found;
}

/** 连线的邻接表：两端都在图里的线才算，不看出口名 */
function graphLinks(graph: Graph, nodes: ReadonlyMap<string, AnyNode>): Links {
  const successors = new Map([...nodes.keys()].map((id) => [id, new Set<string>()]));
  const predecessors = new Map([...nodes.keys()].map((id) => [id, new Set<string>()]));
  for (const edge of graph.edges ?? []) {
    if (nodes.has(edge.source) && nodes.has(edge.target)) {
      successors.get(edge.source)?.add(edge.target);
      predecessors.get(edge.target)?.add(edge.source);
    }
  }
  return { successors, predecessors };
}

/** 从 starts 沿 neighbors 走得到的节点，包括 starts 自己 */
function reachable(
  starts: Iterable<string>,
  neighbors: ReadonlyMap<string, ReadonlySet<string>>,
): Set<string> {
  const seen = new Set(starts);
  const queue = [...seen];
  for (let next = queue.shift(); next !== undefined; next = queue.shift()) {
    for (const neighbor of neighbors.get(next) ?? []) {
      if (!seen.has(neighbor)) {
        seen.add(neighbor);
        queue.push(neighbor);
      }
    }
  }
  return seen;
}

// ---------------------------------------------------------------- 输出声明

/** 节点的输出声明。结束节点的类型同所引用的变量，按图里声明过的类型补上，推不出来为 null */
function declaredOutputs(node: AnyNode, kind: AgentKind, known: KnownTypes): readonly NodeOutput[] {
  if (node.type !== 'end') {
    return nodeOutputs(node, kind);
  }
  // 名字为空的不算输出，同 nodeIo.ts 的 endOutputs
  return (node.config?.outputs ?? [])
    .filter((item) => item.name)
    .map((item) => ({
      name: item.name,
      type: item.value ? (known.get(keyOf(...item.value.ref)) ?? null) : null,
    }));
}

function hasFailBranch(node: AnyNode): boolean {
  return ERROR_POLICY_TYPES.has(node.type) && node.error_policy?.on_error === 'fail_branch';
}

/** targetId 能不能从 node 的 error 出口走到：能走到才能引用它的 error_code、error_message */
function onErrorSide(graph: Graph, node: AnyNode, targetId: string, links: Links): boolean {
  if (!hasFailBranch(node)) {
    return false;
  }
  const starts = (graph.edges ?? [])
    .filter((edge) => edge.source === node.id && edge.source_handle === HANDLE_ERROR)
    .map((edge) => edge.target);
  return reachable(starts, links.successors).has(targetId);
}

function nodeVariables(
  node: AnyNode,
  kind: AgentKind,
  known: KnownTypes,
  withFailure: boolean,
): readonly ScopeVariable[] {
  const outputs = declaredOutputs(node, kind, known);
  const all = withFailure ? [...outputs, ...FAILURE_OUTPUTS] : outputs;
  return all.map((item) => variable(node.id, item, 'node'));
}

function convVariables(graph: Graph): readonly ScopeVariable[] {
  if (graph.kind !== 'chat') {
    return [];
  }
  return (graph.conversation_variables ?? [])
    .filter((item) => item.name)
    .map((item) => variable(NS_CONV, { name: item.name, type: item.type }, 'conv'));
}

function startVariables(nodes: ReadonlyMap<string, AnyNode>, kind: AgentKind): ScopeVariable[] {
  const start = nodes.get(NS_START);
  if (start?.type !== 'start') {
    return [];
  }
  const outputs = declaredOutputs(start, kind, new Map());
  return outputs.map((item) => variable(NS_START, item, 'start'));
}

/** 结束节点以外声明过的变量的类型。结束节点没有出口，不会被另一个结束节点引用 */
function declaredTypes(graph: Graph, nodes: ReadonlyMap<string, AnyNode>): KnownTypes {
  const variables = [...SYS_SCOPE, ...convVariables(graph), ...startVariables(nodes, graph.kind)];
  for (const [id, node] of nodes) {
    if (!NAMESPACE_IDS.has(id) && node.type !== 'end') {
      variables.push(...nodeVariables(node, graph.kind, new Map(), false));
    }
  }
  const types = new Map<string, VarType | null>();
  for (const item of variables) {
    const key = keyOf(item.namespace, item.name);
    if (!types.has(key)) {
      types.set(key, item.type);
    }
  }
  return types;
}

/**
 * 容器给内部节点的变量：迭代的 item、index，循环的 index 和循环变量，source 为 container。
 * M2.1 没有容器。M2.4 在这里按 node.parent_id 给出，同时把容器的上游并入内部节点的上游、
 * 把容器内部的节点从容器外的上游里去掉（agent-v1.md 第 13.2 节）。
 */
function containerGroups(): readonly Group[] {
  return [];
}

// ---------------------------------------------------------------- 整理

function flatten(groups: readonly Group[]): ScopeVariable[] {
  // 节点 id 只有小写字母、数字和下划线，按 UTF-16 比较和后端的码点序一致
  const ordered = [...groups].sort(([a], [b]) => (a < b ? -1 : Number(a > b)));
  return ordered.flatMap(([, variables]) => variables);
}

function unique(variables: readonly ScopeVariable[]): readonly ScopeVariable[] {
  const picked = new Map<string, ScopeVariable>();
  for (const item of variables) {
    const key = keyOf(item.namespace, item.name);
    if (!picked.has(key)) {
      picked.set(key, item);
    }
  }
  return [...picked.values()];
}

/** nodeId 这个节点的配置里能引用的变量；排序同后端：sys、conv、start，然后按节点 id */
export function availableVariables(graph: Graph, nodeId: string): readonly ScopeVariable[] {
  const nodes = nodesById(graph);
  if (!nodes.has(nodeId)) {
    return [];
  }
  const links = graphLinks(graph, nodes);
  const known = declaredTypes(graph, nodes);
  const upstream = reachable(links.predecessors.get(nodeId) ?? [], links.predecessors);
  const groups: Group[] = [];
  for (const [id, node] of nodes) {
    if (id !== nodeId && upstream.has(id) && !NAMESPACE_IDS.has(id)) {
      const failure = onErrorSide(graph, node, nodeId, links);
      groups.push([id, nodeVariables(node, graph.kind, known, failure)]);
    }
  }
  groups.push(...containerGroups());
  const head = [...SYS_SCOPE, ...convVariables(graph)];
  if (nodeId !== NS_START) {
    head.push(...startVariables(nodes, graph.kind));
  }
  return unique([...head, ...flatten(groups)]);
}
