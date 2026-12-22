import {
  containerVariables,
  derivedOutputs,
  ERROR_POLICY_TYPES,
  type NodeOutput,
  nodeOutputs,
  type TypeOf,
} from './nodeIo';
import type { AnyNode, Graph, RefPath, VarType } from './types';

/**
 * 推导类型（agent-v1.md 第 28.1 节「推导类型」）：scope.ts 用，后端是 app/agent/dsl/derived.py。
 *
 * 有的输出类型跟着引用走（结束、迭代、聚合），容器给内部节点的变量也一样（迭代的 item）。
 * 它们按 nodeIo.ts 的 derivedOutputs、containerVariables 算，拿 typeOf(ref) 查引用的类型：
 * - typeOf 按需求值，结果按「节点的输出」「容器变量」两种单位记下来复用；
 * - 推不出来，或者引用之间绕成了环（图本身不合法），就是 null：正在推的单位又被问到时当作推不出来；
 *   环按单位判断，迭代的 output 引用自己的 item 不算环；
 * - sys、conv（只有对话型）、start 的类型是声明好的；节点 id 命名空间先找输出，再找容器变量；
 *   选了失败分支的节点，error_code、error_message 是 string；
 * - 名字为空的不算，同一个命名空间里重名的只认第一个，同 scope.ts。
 */

export const NS_SYS = 'sys';
export const NS_CONV = 'conv';
export const NS_START = 'start';
/** 这些 id 是变量的命名空间，普通节点用了它们（校验报错）也不进作用域 */
export const NAMESPACE_IDS: ReadonlySet<string> = new Set([NS_SYS, NS_CONV, NS_START]);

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

/** 选了失败分支：多一个 error 出口，那一侧能引用 error_code、error_message */
export function hasFailBranch(node: AnyNode): boolean {
  return ERROR_POLICY_TYPES.has(node.type) && node.error_policy?.on_error === 'fail_branch';
}

/** 一张图的推导类型。只在一次查询里用，图变了要重建 */
export interface DerivedTypes {
  readonly typeOf: TypeOf;
  /** 节点的输出，类型跟着引用走的已推导好；不含失败分支的两个输出 */
  outputs(node: AnyNode): readonly NodeOutput[];
  /** 容器给内部节点的变量；不是容器为空 */
  containerVariables(node: AnyNode): readonly NodeOutput[];
}

type Unit = 'outputs' | 'container';
type Hook = (node: AnyNode, typeOf: TypeOf) => readonly NodeOutput[];

function keyOf(namespace: string, name: string): string {
  return JSON.stringify([namespace, name]);
}

function typeNamed(outputs: readonly NodeOutput[], name: string): VarType | null {
  return outputs.find((item) => item.name === name)?.type ?? null;
}

type TypePair = readonly [string, VarType | null];

function convPairs(graph: Graph): TypePair[] {
  if (graph.kind !== 'chat') {
    return [];
  }
  return (graph.conversation_variables ?? [])
    .filter((item) => item.name)
    .map((item) => [keyOf(NS_CONV, item.name), item.type]);
}

function startPairs(graph: Graph, nodes: ReadonlyMap<string, AnyNode>): TypePair[] {
  const start = nodes.get(NS_START);
  if (start?.type !== 'start') {
    return [];
  }
  return nodeOutputs(start, graph.kind).map((item) => [keyOf(NS_START, item.name), item.type]);
}

/** sys、conv（只有对话型）、start 的类型，都是声明好的；重名的只认第一个 */
function fixedTypes(
  graph: Graph,
  nodes: ReadonlyMap<string, AnyNode>,
): Map<string, VarType | null> {
  const pairs: TypePair[] = [
    ...SYS_VARIABLES.map(([name, type]): TypePair => [keyOf(NS_SYS, name), type]),
    ...convPairs(graph),
    ...startPairs(graph, nodes),
  ];
  const types = new Map<string, VarType | null>();
  for (const [key, type] of pairs) {
    if (!types.has(key)) {
      types.set(key, type);
    }
  }
  return types;
}

export function derivedTypes(graph: Graph, nodes: ReadonlyMap<string, AnyNode>): DerivedTypes {
  const fixed = fixedTypes(graph, nodes);
  const memo = new Map<string, readonly NodeOutput[]>();
  const pending = new Set<string>();

  function derive(unit: Unit, node: AnyNode, hook: Hook): readonly NodeOutput[] {
    const key = keyOf(unit, node.id);
    const found = memo.get(key);
    if (found !== undefined) {
      return found;
    }
    if (pending.has(key)) {
      // 引用绕回了正在推的单位：这一圈上的类型都推不出来，也不记下来
      return [];
    }
    pending.add(key);
    try {
      const result = hook(node, typeOf);
      memo.set(key, result);
      return result;
    } finally {
      pending.delete(key);
    }
  }

  const outputs = (node: AnyNode): readonly NodeOutput[] =>
    derive(
      'outputs',
      node,
      (item, lookup) => derivedOutputs(item, lookup) ?? nodeOutputs(item, graph.kind),
    );

  const variables = (node: AnyNode): readonly NodeOutput[] =>
    derive('container', node, (item, lookup) => containerVariables(item, lookup) ?? []);

  /** 输出的名字只看配置，不用推类型：查名字时不会绕进环里 */
  function outputNames(node: AnyNode): readonly string[] {
    const names = nodeOutputs(node, graph.kind).map((item) => item.name);
    return hasFailBranch(node) ? [...names, ...FAILURE_OUTPUTS.map((item) => item.name)] : names;
  }

  function typeOf([namespace, name]: RefPath): VarType | null {
    if (NAMESPACE_IDS.has(namespace)) {
      return fixed.get(keyOf(namespace, name)) ?? null;
    }
    const node = nodes.get(namespace);
    if (!node) {
      return null;
    }
    if (outputNames(node).includes(name)) {
      const typed = hasFailBranch(node) ? [...outputs(node), ...FAILURE_OUTPUTS] : outputs(node);
      return typeNamed(typed, name);
    }
    return typeNamed(variables(node), name);
  }

  return { typeOf, outputs, containerVariables: variables };
}
