import { useI18n } from 'vue-i18n';
import type { AnyNode, CompareOp, Graph, VarType } from '../dsl/types';

/**
 * 节点、出口、变量类型、运算符的文案键（locales/agentNodes/），以及按图取节点、变量来源的显示名。
 * 问题列表、变量选择器、模板编辑器、以后的画布卡片都按这里取名字，不各自拼键。
 */

const VAR_TYPE_FLAGS: Record<VarType, true> = {
  string: true,
  number: true,
  boolean: true,
  object: true,
  file: true,
  'array[string]': true,
  'array[number]': true,
  'array[boolean]': true,
  'array[object]': true,
  'array[file]': true,
};
/** 生成类型里的全部变量类型；用 Record 写，生成的类型加了取值时这里编译不过 */
export const VAR_TYPES = Object.keys(VAR_TYPE_FLAGS) as VarType[];

const COMPARE_OP_FLAGS: Record<CompareOp, true> = {
  eq: true,
  ne: true,
  contains: true,
  not_contains: true,
  starts_with: true,
  ends_with: true,
  in: true,
  not_in: true,
  empty: true,
  not_empty: true,
  gt: true,
  ge: true,
  lt: true,
  le: true,
  is_true: true,
  is_false: true,
};
/** 条件里的全部运算符（agent-v1.md 2.7） */
export const COMPARE_OPS = Object.keys(COMPARE_OP_FLAGS) as CompareOp[];

/** 保留的出口名（agent-v1.md 2.3）；条件、类别、按钮的出口名用配置里的名字 */
export const RESERVED_OUTLETS = ['out', 'else', 'timeout', 'body', 'error'] as const;

export function nodeTypeLabelKey(type: string): string {
  return `agentNodes.types.${type}`;
}

export function nodeHintKey(type: string): string {
  return `agentNodes.hints.${type}`;
}

export function outletLabelKey(id: string): string {
  return `agentNodes.outlets.${id}`;
}

/** 键里不能有方括号：array[string] → agentNodes.varTypes.array_string */
export function varTypeLabelKey(type: VarType): string {
  return `agentNodes.varTypes.${type.replace(/\[(\w+)\]$/, '_$1')}`;
}

export function operatorLabelKey(op: CompareOp): string {
  return `agentNodes.operators.${op}`;
}

/** 系统变量、会话变量不是节点，来源名写在 agentCanvas.picker.groups */
const NAMESPACE_GROUPS: Readonly<Record<string, string>> = {
  sys: 'agentCanvas.picker.groups.sys',
  conv: 'agentCanvas.picker.groups.conv',
};

export interface NodeNames {
  /** 类型名；没有文案的类型（以后的版本建的）原样返回 */
  typeName(type: string): string;
  /** 节点的显示名：title，没有时用类型名 */
  nodeName(node: Pick<AnyNode, 'type' | 'title'>): string;
  /** 变量来源的显示名：sys、conv 写「系统」「会话」，节点 id 写节点名，图里没有的原样返回 */
  sourceName(graph: Graph | null, namespace: string): string;
}

export function useNodeNames(): NodeNames {
  const { t, te } = useI18n();

  function typeName(type: string): string {
    const key = nodeTypeLabelKey(type);
    return te(key) ? t(key) : type;
  }

  function nodeName(node: Pick<AnyNode, 'type' | 'title'>): string {
    return node.title?.trim() || typeName(node.type);
  }

  function sourceName(graph: Graph | null, namespace: string): string {
    const group = NAMESPACE_GROUPS[namespace];
    if (group) {
      return t(group);
    }
    const node = graph?.nodes?.find((item) => item.id === namespace);
    return node ? nodeName(node) : namespace;
  }

  return { typeName, nodeName, sourceName };
}
