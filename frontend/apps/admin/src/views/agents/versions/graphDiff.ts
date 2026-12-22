import { jsonPointer } from '@/workflow/dsl/graph';
import type { AnyNode, ConversationVariable, Edge, Graph } from '@/workflow/dsl/types';

/**
 * 版本对比（admin-agent-v1.md 第 6 节）：两张图的差别，纯函数。before 是旧的一侧（历史版本），
 * after 是新的一侧（当前草稿）。
 * - 节点按 id 对齐，会话变量按名字对齐，连线按 (source, source_handle, target) 比；数组里的先后不算改动；
 * - layout 和执行无关，不比（同后端算 graph_hash）；dsl_version、kind 不比：版本的图已升级到
 *   当前的 DSL 版本，类型创建后不能改；
 * - 修改的节点逐项列出叶子字段：对象按键、数组按下标往下比，一侧是对象或数组而另一侧不是时，这一处整个算一项；
 * - 缺项和 null 都算没有值，两者之间不算改动（后端可空字段的默认值是 null，没填和填了默认值算同一张图）。
 */

export type ChangeKind = 'added' | 'removed' | 'changed';

/** 一个叶子字段的前后值；undefined 是这一侧没有这一项 */
export interface FieldChange {
  /**
   * JSON Pointer：节点的从节点算起（/config/model/model_or_route），会话变量的从这个变量算起（/type），
   * 运行上限的从整张图算起（/limits/timeout_seconds）
   */
  readonly path: string;
  readonly before: unknown;
  readonly after: unknown;
}

/** 按 key（节点 id、会话变量名）对齐的一项 */
export interface ItemChange<T> {
  readonly key: string;
  readonly kind: ChangeKind;
  /** 旧的一侧；新增的为 null */
  readonly before: T | null;
  /** 新的一侧；删除的为 null */
  readonly after: T | null;
  /** 改了的叶子字段；新增、删除的为空 */
  readonly fields: readonly FieldChange[];
}

export type NodeChange = ItemChange<AnyNode>;
export type VariableChange = ItemChange<ConversationVariable>;

export interface GraphDiff {
  /** 新增、修改的按新图里的先后，删除的接在后面（按旧图里的先后）；会话变量同样 */
  readonly nodes: readonly NodeChange[];
  readonly addedEdges: readonly Edge[];
  readonly removedEdges: readonly Edge[];
  readonly conversationVariables: readonly VariableChange[];
  /** 整次运行的上限（图上的 limits） */
  readonly limits: readonly FieldChange[];
}

type Segment = string | number;
type PlainObject = Record<string, unknown>;

function isPlainObject(value: unknown): value is PlainObject {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** 缺项和 null 都算没有值 */
function isAbsent(value: unknown): boolean {
  return value === undefined || value === null;
}

/** 两侧的键：旧的一侧的先后在前，新的一侧多出的接在后面 */
function keysOf(before: PlainObject, after: PlainObject): string[] {
  return [...new Set([...Object.keys(before), ...Object.keys(after)])];
}

function collectChanges(
  before: unknown,
  after: unknown,
  path: readonly Segment[],
  out: FieldChange[],
): void {
  if (Array.isArray(before) && Array.isArray(after)) {
    const length = Math.max(before.length, after.length);
    for (let index = 0; index < length; index += 1) {
      collectChanges(before[index], after[index], [...path, index], out);
    }
    return;
  }
  if (isPlainObject(before) && isPlainObject(after)) {
    for (const key of keysOf(before, after)) {
      collectChanges(before[key], after[key], [...path, key], out);
    }
    return;
  }
  if (before !== after && !(isAbsent(before) && isAbsent(after))) {
    out.push({ path: jsonPointer(path), before, after });
  }
}

/** 叶子字段的改动，路径从 prefix 算起 */
function fieldChanges(before: unknown, after: unknown, prefix: readonly Segment[] = []) {
  const out: FieldChange[] = [];
  collectChanges(before, after, prefix, out);
  return out;
}

/** 同一个 key 出现多次时取第一个（同 dsl/graph.ts 的 findNode） */
function indexBy<T>(items: readonly T[], keyOf: (item: T) => string): Map<string, T> {
  const map = new Map<string, T>();
  for (const item of items) {
    const key = keyOf(item);
    if (!map.has(key)) {
      map.set(key, item);
    }
  }
  return map;
}

function diffItems<T>(
  before: readonly T[],
  after: readonly T[],
  keyOf: (item: T) => string,
): ItemChange<T>[] {
  const previous = indexBy(before, keyOf);
  const next = indexBy(after, keyOf);
  const changes: ItemChange<T>[] = [];
  for (const [key, item] of next) {
    const old = previous.get(key);
    if (old === undefined) {
      changes.push({ key, kind: 'added', before: null, after: item, fields: [] });
      continue;
    }
    const fields = fieldChanges(old, item);
    if (fields.length > 0) {
      changes.push({ key, kind: 'changed', before: old, after: item, fields });
    }
  }
  for (const [key, item] of previous) {
    if (!next.has(key)) {
      changes.push({ key, kind: 'removed', before: item, after: null, fields: [] });
    }
  }
  return changes;
}

/** 连线的键，同画布里 Vue Flow 的 edge.id（admin-agent-v1.md 第 4.2 节） */
export function edgeKey(edge: Edge): string {
  return `${edge.source}:${edge.source_handle}->${edge.target}`;
}

/** edges 里有、other 里没有的连线；重复的只留一条 */
function edgesMissingFrom(edges: readonly Edge[], other: readonly Edge[]): Edge[] {
  const keys = new Set(other.map(edgeKey));
  return [...indexBy(edges, edgeKey).values()].filter((edge) => !keys.has(edgeKey(edge)));
}

export function diffGraphs(before: Graph, after: Graph): GraphDiff {
  const beforeEdges = before.edges ?? [];
  const afterEdges = after.edges ?? [];
  return {
    nodes: diffItems(before.nodes ?? [], after.nodes ?? [], (node) => node.id),
    addedEdges: edgesMissingFrom(afterEdges, beforeEdges),
    removedEdges: edgesMissingFrom(beforeEdges, afterEdges),
    conversationVariables: diffItems(
      before.conversation_variables ?? [],
      after.conversation_variables ?? [],
      (variable) => variable.name,
    ),
    limits: fieldChanges(before.limits ?? {}, after.limits ?? {}, ['limits']),
  };
}

/** 两张图除了布局一模一样 */
export function isEmptyDiff(diff: GraphDiff): boolean {
  return [
    diff.nodes,
    diff.addedEdges,
    diff.removedEdges,
    diff.conversationVariables,
    diff.limits,
  ].every((list) => list.length === 0);
}
