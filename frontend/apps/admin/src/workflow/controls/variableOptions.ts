import type { ScopeVariable, VariableSource } from '../dsl/scope';
import type { Graph, VarType } from '../dsl/types';

/**
 * 变量选择器的候选（admin-agent-v1.md 第 4.5 节）：在 availableVariables 的结果上按位置过滤、分组。
 * 纯函数，不依赖 Vue。
 */

export interface VariableFilter {
  /** 允许的类型，完全相等才算；不给时不按类型过滤 */
  types?: readonly VarType[];
  /** 模板里：除文件以外的类型都行，推不出类型的也给（发布校验再查） */
  template?: boolean;
  /** 只要可信变量（sys.*）：系统提示词、补充说明 */
  trustedOnly?: boolean;
  /** 再按位置自己的规则筛（如资料只要知识检索节点的 result）；不给时不筛 */
  accept?: (variable: ScopeVariable) => boolean;
}

const FILE_TYPES: ReadonlySet<VarType> = new Set<VarType>(['file', 'array[file]']);

/** M5 做前台上传之前，开始节点的 files 恒为空数组，不给选 */
const HIDDEN_VARIABLES: ReadonlySet<string> = new Set(['start.files']);

export function refKey(namespace: string, name: string): string {
  return `${namespace}.${name}`;
}

/** 模板里的占位符原文（agent-v1.md 2.6） */
export function placeholderText(namespace: string, name: string): string {
  return `{{#${namespace}.${name}#}}`;
}

function typeAllowed(type: VarType | null, filter: VariableFilter): boolean {
  if (filter.template) {
    return type === null || !FILE_TYPES.has(type);
  }
  return !filter.types || (type !== null && filter.types.includes(type));
}

export function pickableVariables(
  variables: readonly ScopeVariable[],
  filter: VariableFilter = {},
): ScopeVariable[] {
  return variables.filter(
    (variable) =>
      !HIDDEN_VARIABLES.has(refKey(variable.namespace, variable.name)) &&
      (!filter.trustedOnly || variable.trusted) &&
      typeAllowed(variable.type, filter) &&
      (filter.accept?.(variable) ?? true),
  );
}

/** 一组候选：系统、会话、开始、各上游节点（一个节点一组）、容器的当前项 */
export interface VariableGroup {
  key: string;
  source: VariableSource;
  /** 开始、节点、容器组是节点 id；系统、会话组为 null */
  nodeId: string | null;
  items: ScopeVariable[];
}

const SOURCE_ORDER: readonly VariableSource[] = ['sys', 'conv', 'start', 'node', 'container'];

interface Adjacency {
  indegree: Map<string, number>;
  next: Map<string, string[]>;
}

/** 只算两端都在图里的线 */
function adjacencyOf(graph: Graph): Adjacency {
  const indegree = new Map((graph.nodes ?? []).map((node) => [node.id, 0]));
  const next = new Map<string, string[]>();
  for (const { source, target } of graph.edges ?? []) {
    const count = indegree.get(target);
    if (count === undefined || !indegree.has(source)) {
      continue;
    }
    indegree.set(target, count + 1);
    next.set(source, [...(next.get(source) ?? []), target]);
  }
  return { indegree, next };
}

/** 去掉一个已排好的节点：下游入度减一，减到 0 的可以排了 */
function release(id: string, adjacency: Adjacency): string[] {
  const ready: string[] = [];
  for (const target of adjacency.next.get(id) ?? []) {
    const left = (adjacency.indegree.get(target) ?? 0) - 1;
    adjacency.indegree.set(target, left);
    if (left === 0) {
      ready.push(target);
    }
  }
  return ready;
}

/**
 * 节点在图上的先后：从入度为 0 的节点（开始）起按连线拓扑排序，同时就绪的按 nodes 里的顺序；
 * 环上（和环的下游）的节点排不出先后，按 nodes 里的顺序排在最后。
 */
export function graphOrder(graph: Graph): Map<string, number> {
  const nodes = graph.nodes ?? [];
  const adjacency = adjacencyOf(graph);
  const queue = nodes
    .filter((node) => adjacency.indegree.get(node.id) === 0)
    .map((node) => node.id);
  const order = new Map<string, number>();
  for (let id = queue.shift(); id !== undefined; id = queue.shift()) {
    order.set(id, order.size);
    queue.push(...release(id, adjacency));
  }
  nodes.filter((node) => !order.has(node.id)).forEach((node) => order.set(node.id, order.size));
  return order;
}

function groupKey(variable: ScopeVariable): string {
  return variable.source === 'sys' || variable.source === 'conv'
    ? variable.source
    : `${variable.source}:${variable.namespace}`;
}

/** 按来源分组：系统、会话、开始在前，上游节点按图上的先后，容器的当前项最后；组内保持原顺序 */
export function groupVariables(variables: readonly ScopeVariable[], graph: Graph): VariableGroup[] {
  const groups = new Map<string, VariableGroup>();
  for (const variable of variables) {
    const key = groupKey(variable);
    const group = groups.get(key) ?? {
      key,
      source: variable.source,
      nodeId: key === variable.source ? null : variable.namespace,
      items: [],
    };
    group.items.push(variable);
    groups.set(key, group);
  }
  const order = graphOrder(graph);
  const position = (group: VariableGroup) =>
    group.nodeId === null ? -1 : (order.get(group.nodeId) ?? order.size);
  const rank = (group: VariableGroup) => SOURCE_ORDER.indexOf(group.source);
  return [...groups.values()].sort((a, b) => rank(a) - rank(b) || position(a) - position(b));
}

/** 按关键词筛：组名命中时整组保留，否则只留名字命中的；不分大小写 */
export function filterGroups<G extends { title: string; items: readonly ScopeVariable[] }>(
  groups: readonly G[],
  keyword: string,
): G[] {
  const needle = keyword.trim().toLowerCase();
  if (!needle) {
    return [...groups];
  }
  return groups
    .map((group) =>
      group.title.toLowerCase().includes(needle)
        ? group
        : { ...group, items: group.items.filter((item) => item.name.includes(needle)) },
    )
    .filter((group) => group.items.length > 0);
}
