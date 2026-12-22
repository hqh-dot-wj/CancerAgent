import type { VarType } from '../dsl/types';
import { defaultEditable } from './fieldDecl';

/**
 * 取值输入（ValueOrRefInput，admin-agent-v1.md 第 4.5 节）的规则：哪些类型能直接填常量。
 * 常量的控件同字段声明的默认值（FieldDefaultInput）：文本、数字、是否、文本列表；其余类型（对象、文件、
 * 别的数组）只能选变量。纯函数，不依赖 Vue。
 */

/** 类型推不出来时，按已填的常量本身推；什么都没填时当文本 */
function inferredType(value: unknown): VarType | null {
  if (value === null || value === undefined || typeof value === 'string') {
    return 'string';
  }
  if (typeof value === 'number') {
    return 'number';
  }
  if (typeof value === 'boolean') {
    return 'boolean';
  }
  const strings = Array.isArray(value) && value.every((item) => typeof item === 'string');
  return strings ? 'array[string]' : null;
}

/**
 * 常量用哪种类型的控件；为 null 时只能选变量。type 是这个位置要求的类型，推不出来（null）时按 value 推。
 */
export function constantType(type: VarType | null, value: unknown): VarType | null {
  if (type) {
    return defaultEditable(type) ? type : null;
  }
  return inferredType(value);
}

/** 变量选择器只列这种类型的变量；类型推不出来时不按类型过滤 */
export function refTypes(type: VarType | null): readonly VarType[] | undefined {
  return type ? [type] : undefined;
}
