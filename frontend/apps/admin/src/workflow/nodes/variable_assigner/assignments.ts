import { elementOf } from '../../dsl/conditions';
import type { ConversationVariable, Graph, NodeConfigOf, NodeOf, VarType } from '../../dsl/types';

/**
 * 变量赋值的各项（agent-v1.md 第 3.2 节，后端 app/agent/dsl/nodes/variable_assigner.py）：每项写一个会话变量，
 * 操作是设为、追加（只用于数组，值是元素类型）、清空（没有值）。1–20 项。纯函数，不依赖 Vue。
 * 换了变量或操作时，值的类型变了就清空；前后有一头推不出类型（变量没选、会话变量删了）时照留，交给发布校验。
 */

export type VariableAssignerConfig = NodeConfigOf<'variable_assigner'>;
export type Assignment = NonNullable<VariableAssignerConfig['items']>[number];
export type AssignOp = Assignment['op'];

/** 项数：上限同后端 ASSIGNMENTS_MAX，下限同发布校验 */
export const ASSIGNMENTS_MIN = 1;
export const ASSIGNMENTS_MAX = 20;
/** 下拉框的顺序 */
export const ASSIGN_OPS: readonly AssignOp[] = ['set', 'append', 'clear'];

export function assignmentsOf(node: NodeOf<'variable_assigner'>): readonly Assignment[] {
  return node.config?.items ?? [];
}

export function newAssignment(): Assignment {
  return { variable: null, op: 'set', value: null };
}

/** 能选的会话变量：只有对话型有，名字空着的不算 */
export function conversationVariables(graph: Graph): readonly ConversationVariable[] {
  if (graph.kind !== 'chat') {
    return [];
  }
  return (graph.conversation_variables ?? []).filter((item) => item.name);
}

/** 变量的类型；没选、或图里没有这个会话变量时为 null */
export function variableType(
  variables: readonly ConversationVariable[],
  name: string | null | undefined,
): VarType | null {
  return variables.find((item) => item.name === name)?.type ?? null;
}

function isArray(type: VarType | null): boolean {
  return type !== null && elementOf(type) !== null;
}

/** 操作下拉列哪些：追加只对数组出现；已选的照样列出（手写的图），由发布校验报问题 */
export function assignOpChoices(type: VarType | null, current: AssignOp): AssignOp[] {
  return ASSIGN_OPS.filter((op) => op !== 'append' || isArray(type) || op === current);
}

/** 值应是的类型：设为同变量的类型，追加是元素类型；清空没有值、变量的类型推不出来时为 null */
export function assignValueType(op: AssignOp, type: VarType | null): VarType | null {
  if (!type || op === 'clear') {
    return null;
  }
  return op === 'append' ? elementOf(type) : type;
}

function keptValue(
  item: Assignment,
  op: AssignOp,
  before: VarType | null,
  after: VarType | null,
): Assignment['value'] {
  if (op === 'clear') {
    return null;
  }
  if (before && after && before !== after) {
    return null;
  }
  return item.value ?? null;
}

/** 换了变量：from、to 是换之前、之后变量的类型；新变量不是数组时，追加改成设为 */
export function withVariable(
  item: Assignment,
  variable: string,
  from: VarType | null,
  to: VarType | null,
): Assignment {
  const op: AssignOp = item.op === 'append' && to !== null && !isArray(to) ? 'set' : item.op;
  const value = keptValue(item, op, assignValueType(item.op, from), assignValueType(op, to));
  return { variable, op, value };
}

/** 换了操作：type 是变量的类型；清空时去掉值 */
export function withAssignOp(item: Assignment, op: AssignOp, type: VarType | null): Assignment {
  const value = keptValue(item, op, assignValueType(item.op, type), assignValueType(op, type));
  return { ...item, op, value };
}
