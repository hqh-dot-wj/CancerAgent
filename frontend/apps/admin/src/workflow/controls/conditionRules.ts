import { operatorApplies, operatorsFor, rightType, takesRight } from '../dsl/conditions';
import type { CompareOp, Condition, ConditionItem, Ref, VarType } from '../dsl/types';

/**
 * 条件编辑器（admin-agent-v1.md 第 4.5 节）的就地规则：一行比较换了左边或运算符之后，运算符和右边怎么跟着变。
 * 类型 → 运算符的表、右边的类型在 dsl/conditions.ts（同后端 app/agent/dsl/conditions.py）。
 * 左边的类型推不出来（引用找不到，或是结束节点那种「同所引用的变量」）时记作 null：这时不动运算符和右边，
 * 由发布校验报问题。纯函数，不依赖 Vue。
 */

/** 一组条件的行数：1–10（上限同后端 CONDITION_ITEMS_MAX，下限同发布校验） */
export const CONDITION_ITEMS_MIN = 1;
export const CONDITION_ITEMS_MAX = 10;

export type ConditionLogic = Condition['logic'];

export function newConditionItem(): ConditionItem {
  return { left: null, op: null, right: null };
}

/** 新建分支时的条件：一行空的比较 */
export function newCondition(): Condition {
  return { logic: 'and', items: [newConditionItem()] };
}

export function toggledLogic(logic: ConditionLogic | undefined): ConditionLogic {
  return logic === 'or' ? 'and' : 'or';
}

export function sameRef(a: Ref | null | undefined, b: Ref | null | undefined): boolean {
  return a?.ref[0] === b?.ref[0] && a?.ref[1] === b?.ref[1];
}

/** 运算符下拉列哪些：左边的类型能用的；类型推不出来时只列已选的（先改左边） */
export function operatorChoices(
  left: VarType | null,
  current: CompareOp | null | undefined,
): readonly CompareOp[] {
  if (left) {
    return operatorsFor(left);
  }
  return current ? [current] : [];
}

/** 这一行有没有右边：选了运算符、且不是 empty、not_empty、is_true、is_false */
export function hasRight(op: CompareOp | null | undefined): boolean {
  return op !== null && op !== undefined && takesRight(op);
}

/** 右边应是的类型；运算符没选、没有右边或左边的类型推不出来时为 null */
export function expectedRight(
  op: CompareOp | null | undefined,
  left: VarType | null,
): VarType | null {
  return op && left ? rightType(op, left) : null;
}

/** 换了左边的类型：已选的运算符还能用就留着，否则换成新类型的第一个（下拉框的第一项） */
function keptOp(op: CompareOp | null | undefined, left: VarType | null): CompareOp | null {
  if (!left) {
    return op ?? null;
  }
  if (op && operatorApplies(op, left)) {
    return op;
  }
  return operatorsFor(left)[0] ?? null;
}

/** 新运算符没有右边时清空；前后右边的类型都推得出来、又不一样时清空；其余照留 */
function keptRight(
  item: ConditionItem,
  op: CompareOp | null,
  before: VarType | null,
  after: VarType | null,
): ConditionItem['right'] {
  if (!hasRight(op)) {
    return null;
  }
  if (before && after && before !== after) {
    return null;
  }
  return item.right ?? null;
}

/** 选了新的左边：from、to 是换之前、之后左边的类型 */
export function withLeft(
  item: ConditionItem,
  left: Ref,
  from: VarType | null,
  to: VarType | null,
): ConditionItem {
  const op = keptOp(item.op, to);
  const right = keptRight(item, op, expectedRight(item.op, from), expectedRight(op, to));
  return { left, op, right };
}

/** 换了运算符：left 是左边的类型 */
export function withOp(item: ConditionItem, op: CompareOp, left: VarType | null): ConditionItem {
  const right = keptRight(item, op, expectedRight(item.op, left), expectedRight(op, left));
  return { ...item, op, right };
}
