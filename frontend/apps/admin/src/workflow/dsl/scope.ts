import {
  type DerivedTypes,
  derivedTypes,
  FAILURE_OUTPUTS,
  hasFailBranch,
  NAMESPACE_IDS,
  NS_CONV,
  NS_START,
  NS_SYS,
  SYS_VARIABLES,
} from './derived';
import { CONTAINER_TYPES, HANDLE_ERROR, type NodeOutput } from './nodeIo';
import type { AnyNode, Graph, VarType } from './types';

export { FAILURE_OUTPUTS, SYS_VARIABLES } from './derived';

/**
 * 某个位置能引用哪些变量（admin-agent-v1.md 第 4.5 节「变量选择器」）。规则和后端发布校验一致：
 * 后端是 app/agent/dsl/scope.py，两边都跑 docs/api/dsl-fixtures/ 的共用样例。
 *
 * - 顺序固定：sys、conv（只有对话型）、start，然后按 id（码点序）列上游节点的输出和容器变量；
 * - 上游沿连线反向求，不看出口名，有一端不在图里的线不算；节点不是自己的上游；
 * - start 是命名空间：除开始节点自己以外都能用，不要求连通；
 * - 名字为空的声明不算；同一个命名空间里重名的只留第一个；
 * - 失败分支的 error_code、error_message：节点 error 出口走得到的下游都能用，经其他出口也走得到的同样算
 *   （agent-v1.md 第 13.2 节；运行时没走 error 时读到 null，同读没跑到的节点的输出）。
 *
 * 容器（迭代、循环，agent-v1.md 第 28.1 节「作用域」）：
 * - 节点所在的作用域是它的容器，主图为 null；parent_id 指向的不是迭代、循环（不存在、别的类型、
 *   就是自己）时按主图上的节点算。上游只沿同一作用域里的连线求；
 * - 容器内的节点：同一作用域里的上游，加上容器眼里的变量（容器在主图里的上游），容器自己的输出不在内；
 *   另有一组容器变量，命名空间是容器 id，source 为 container，和节点组一起按 id 排；
 * - 容器每轮跑完时取值的地方（bodyVariables）：容器眼里的变量、容器内的全部节点（选了失败分支的
 *   带上失败输出）和容器变量；
 * - 容器外的节点：容器内的节点永远不是它的上游，只能用容器的输出。
 * 类型跟着引用走的输出（结束、迭代、聚合）和容器变量按需推导，见 derived.ts。
 * 节点的输出按 nodeIo.ts 算，不经注册表：图里还没开放的节点类型也照样有输出。
 */

/** 变量的来源，决定变量选择器里的分组；container 是容器提供的 item、index 和循环变量（M2.4） */
export type VariableSource = 'sys' | 'conv' | 'start' | 'node' | 'container';

/** 一个能引用的变量，字段和后端的 ScopeVariable 一一对应 */
export interface ScopeVariable {
  /** sys、conv、start、节点 id 或容器 id */
  readonly namespace: string;
  readonly name: string;
  /** 推不出类型时为 null：类型跟着引用走（结束、迭代、聚合的输出），又推不出来 */
  readonly type: VarType | null;
  /** 只有 sys 可信（agent-v1.md 第 2.5 节）：系统提示词这类位置只能用可信变量 */
  readonly trusted: boolean;
  readonly source: VariableSource;
}

/** 一个命名空间（节点 id 或容器 id）和它的变量；排序后拼在 sys、conv、start 之后 */
type Group = readonly [string, readonly ScopeVariable[]];

type Adjacency = ReadonlyMap<string, ReadonlySet<string>>;

/** 一张图的作用域：推导的类型在一次查询里共用 */
interface GraphScope {
  readonly graph: Graph;
  readonly nodes: ReadonlyMap<string, AnyNode>;
  readonly successors: Adjacency;
  /** 只含同一作用域里的连线 */
  readonly scoped: Adjacency;
  readonly parents: ReadonlyMap<string, string | null>;
  readonly types: DerivedTypes;
  readonly errorSides: Map<string, ReadonlySet<string>>;
}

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

function emptyAdjacency(nodes: ReadonlyMap<string, AnyNode>): Map<string, Set<string>> {
  return new Map([...nodes.keys()].map((id) => [id, new Set<string>()]));
}

/** 从 starts 沿 neighbors 走得到的节点，包括 starts 自己 */
function reachable(starts: Iterable<string>, neighbors: Adjacency): Set<string> {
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

function containerIdOf(nodes: ReadonlyMap<string, AnyNode>, node: AnyNode): string | null {
  const parentId = node.parent_id;
  if (!parentId || parentId === node.id) {
    return null;
  }
  const parent = nodes.get(parentId);
  return parent && CONTAINER_TYPES.has(parent.type) ? parentId : null;
}

/**
 * 节点 → 所在的容器 id，主图上的为 null（agent-v1.md 第 28.2 节）。parent_id 指向的不是迭代或循环时
 * 按主图上的节点算：结构校验另报 FIELD_INVALID，免得一个错误再引出一串跨边界的连线。
 */
export function containerParents(graph: Graph): Map<string, string | null> {
  const nodes = nodesById(graph);
  return new Map([...nodes].map(([id, node]) => [id, containerIdOf(nodes, node)]));
}

function graphScope(graph: Graph): GraphScope {
  const nodes = nodesById(graph);
  const parents = new Map([...nodes].map(([id, node]) => [id, containerIdOf(nodes, node)]));
  const successors = emptyAdjacency(nodes);
  const scoped = emptyAdjacency(nodes);
  // 两端都在图里的线才算，不看出口名；scoped 是反向的，只留两端在同一作用域里的
  for (const edge of graph.edges ?? []) {
    if (nodes.has(edge.source) && nodes.has(edge.target)) {
      successors.get(edge.source)?.add(edge.target);
      if (parents.get(edge.source) === parents.get(edge.target)) {
        scoped.get(edge.target)?.add(edge.source);
      }
    }
  }
  const types = derivedTypes(graph, nodes);
  return { graph, nodes, successors, scoped, parents, types, errorSides: new Map() };
}

// ---------------------------------------------------------------- 各组变量

function convVariables(graph: Graph): readonly ScopeVariable[] {
  if (graph.kind !== 'chat') {
    return [];
  }
  return (graph.conversation_variables ?? [])
    .filter((item) => item.name)
    .map((item) => variable(NS_CONV, { name: item.name, type: item.type }, 'conv'));
}

function startVariables(scope: GraphScope): readonly ScopeVariable[] {
  const start = scope.nodes.get(NS_START);
  if (start?.type !== 'start') {
    return [];
  }
  return scope.types.outputs(start).map((item) => variable(NS_START, item, 'start'));
}

function nodeGroup(scope: GraphScope, nodeId: string, failure: boolean): readonly ScopeVariable[] {
  const node = scope.nodes.get(nodeId);
  const outputs = node ? scope.types.outputs(node) : [];
  const all = failure ? [...outputs, ...FAILURE_OUTPUTS] : outputs;
  return all.map((item) => variable(nodeId, item, 'node'));
}

function containerGroup(scope: GraphScope, containerId: string): Group {
  const container = scope.nodes.get(containerId);
  const variables = container ? scope.types.containerVariables(container) : [];
  return [containerId, variables.map((item) => variable(containerId, item, 'container'))];
}

/** targetId 能不能从 nodeId 的 error 出口走到：能走到才能引用它的 error_code、error_message */
function onErrorSide(scope: GraphScope, nodeId: string, targetId: string): boolean {
  const node = scope.nodes.get(nodeId);
  if (!node || !hasFailBranch(node)) {
    return false;
  }
  let side = scope.errorSides.get(nodeId);
  if (!side) {
    const starts = (scope.graph.edges ?? [])
      .filter((edge) => edge.source === nodeId && edge.source_handle === HANDLE_ERROR)
      .map((edge) => edge.target);
    side = reachable(starts, scope.successors);
    scope.errorSides.set(nodeId, side);
  }
  return side.has(targetId);
}

/** 同一作用域里沿连线反向走得到的节点，按图里的顺序；不含自己和命名空间 */
function upstreamOf(scope: GraphScope, nodeId: string): string[] {
  const found = reachable(scope.scoped.get(nodeId) ?? [], scope.scoped);
  return [...scope.nodes.keys()].filter(
    (other) => found.has(other) && other !== nodeId && !NAMESPACE_IDS.has(other),
  );
}

/**
 * nodeId 眼里的节点组和容器变量组（sys、conv、start 另拼）：同一作用域里的上游各一组；
 * 在容器里的，再加上容器眼里的各组和容器变量。visiting 防的是 parent_id 互相指向的草稿。
 */
function seenBy(scope: GraphScope, nodeId: string, visiting: ReadonlySet<string>): Group[] {
  const groups: Group[] = upstreamOf(scope, nodeId).map((id) => [
    id,
    nodeGroup(scope, id, onErrorSide(scope, id, nodeId)),
  ]);
  const parentId = scope.parents.get(nodeId) ?? null;
  if (parentId !== null && !visiting.has(parentId)) {
    groups.push(...seenBy(scope, parentId, new Set([...visiting, nodeId])));
    groups.push(containerGroup(scope, parentId));
  }
  return groups;
}

// ---------------------------------------------------------------- 整理

function flatten(groups: readonly Group[]): ScopeVariable[] {
  // 节点 id 只有小写字母、数字和下划线，按 UTF-16 比较和后端的码点序一致；
  // 排序是稳定的，同一个 id 的几组保持加进来的先后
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

function finish(
  scope: GraphScope,
  nodeId: string,
  groups: readonly Group[],
): readonly ScopeVariable[] {
  const head = [...SYS_SCOPE, ...convVariables(scope.graph)];
  if (nodeId !== NS_START) {
    head.push(...startVariables(scope));
  }
  return unique([...head, ...flatten(groups)]);
}

/** nodeId 这个节点的配置里能引用的变量；排序同后端：sys、conv、start，然后按 id */
export function availableVariables(graph: Graph, nodeId: string): readonly ScopeVariable[] {
  const scope = graphScope(graph);
  if (!scope.nodes.has(nodeId)) {
    return [];
  }
  return finish(scope, nodeId, seenBy(scope, nodeId, new Set()));
}

/**
 * 容器每轮跑完时取值的地方（迭代的 output，循环的 updates[].value、break_condition）能引用的变量：
 * 容器眼里的变量、直接放在容器里的全部节点（选了失败分支的带上失败输出）和容器变量。
 */
export function bodyVariables(graph: Graph, containerId: string): readonly ScopeVariable[] {
  const scope = graphScope(graph);
  if (!scope.nodes.has(containerId)) {
    return [];
  }
  const groups = seenBy(scope, containerId, new Set());
  for (const [id, parentId] of scope.parents) {
    const node = scope.nodes.get(id);
    if (parentId === containerId && node) {
      groups.push([id, nodeGroup(scope, id, hasFailBranch(node))]);
    }
  }
  groups.push(containerGroup(scope, containerId));
  return finish(scope, containerId, groups);
}
