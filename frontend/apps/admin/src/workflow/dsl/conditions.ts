import type { CompareOp, VarType } from './types';

/**
 * 条件的「类型 → 运算符」表（agent-v1.md 第 2.7 节），M2.2 的条件编辑器按它列运算符、选右边的输入。
 * 和后端 app/agent/dsl/conditions.py 的 OPERATORS_BY_TYPE、right_type 一致，对照表在
 * docs/api/dsl-fixtures/ 里，两边的测试都跑。
 */

const EMPTINESS: readonly CompareOp[] = ['empty', 'not_empty'];
const SCALAR_ARRAY: readonly CompareOp[] = ['contains', 'not_contains', ...EMPTINESS];

/** 左边的类型能用哪些运算符；顺序同设计文档的表，下拉框也按这个顺序 */
export const OPERATORS_BY_TYPE: Readonly<Record<VarType, readonly CompareOp[]>> = {
  string: [
    'eq',
    'ne',
    'contains',
    'not_contains',
    'starts_with',
    'ends_with',
    'in',
    'not_in',
    ...EMPTINESS,
  ],
  number: ['eq', 'ne', 'gt', 'ge', 'lt', 'le', ...EMPTINESS],
  boolean: ['is_true', 'is_false', ...EMPTINESS],
  'array[string]': SCALAR_ARRAY,
  'array[number]': SCALAR_ARRAY,
  'array[boolean]': SCALAR_ARRAY,
  object: EMPTINESS,
  file: EMPTINESS,
  'array[object]': EMPTINESS,
  'array[file]': EMPTINESS,
};

/** 没有右边的运算符 */
export const UNARY_OPS: ReadonlySet<CompareOp> = new Set<CompareOp>([
  'empty',
  'not_empty',
  'is_true',
  'is_false',
]);

/** 右边是左边类型的数组 */
const MEMBERSHIP_OPS: ReadonlySet<CompareOp> = new Set<CompareOp>(['in', 'not_in']);

const ARRAY_OF: Readonly<Partial<Record<VarType, VarType>>> = {
  string: 'array[string]',
  number: 'array[number]',
  boolean: 'array[boolean]',
  object: 'array[object]',
  file: 'array[file]',
};

const ELEMENT_OF: Readonly<Partial<Record<VarType, VarType>>> = Object.fromEntries(
  Object.entries(ARRAY_OF).map(([element, array]) => [array, element]),
);

/** 元素类型对应的数组类型；数组不能再套数组，这时为 null */
export function arrayOf(element: VarType): VarType | null {
  return ARRAY_OF[element] ?? null;
}

/** 数组类型的元素类型；不是数组时为 null */
export function elementOf(type: VarType): VarType | null {
  return ELEMENT_OF[type] ?? null;
}

/** 左边是这种类型时能用的运算符 */
export function operatorsFor(left: VarType): readonly CompareOp[] {
  return OPERATORS_BY_TYPE[left];
}

/** 运算符有没有右边：empty、not_empty、is_true、is_false 没有 */
export function takesRight(op: CompareOp): boolean {
  return !UNARY_OPS.has(op);
}

/** 运算符能不能用于这种类型的左边 */
export function operatorApplies(op: CompareOp, left: VarType): boolean {
  return OPERATORS_BY_TYPE[left].includes(op);
}

/**
 * 右边应是什么类型；没有右边、或运算符不适用于左边的类型时为 null。
 * in、not_in 的右边是左边类型的数组；左边是数组时，contains、not_contains 的右边是元素类型；
 * 其余和左边相同。
 */
export function rightType(op: CompareOp, left: VarType): VarType | null {
  if (!takesRight(op) || !operatorApplies(op, left)) {
    return null;
  }
  if (MEMBERSHIP_OPS.has(op)) {
    return arrayOf(left);
  }
  return elementOf(left) ?? left;
}
