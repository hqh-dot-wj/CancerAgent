import type { ConstValue, FieldDecl, VarType } from '../dsl/types';

/**
 * 字段声明（agent-v1.md 第 3.1 节）的就地规则：名字的输入掩码、重名和保留名、新建一行、换类型。
 * 能用哪些类型、哪些名字保留由调用方给（开始节点、大模型的 JSON 字段……各不相同）。
 */

export const FIELD_NAME_MAX_LENGTH = 64;
export const FIELD_LABEL_MAX_LENGTH = 50;
export const FIELD_OPTIONS_MAX = 50;
export const FIELD_OPTION_MAX_LENGTH = 100;

/** 模型按字段输出 JSON 时能声明的类型（大模型节点的 JSON 输出、技能节点的结构化输出），同后端 LLM_JSON_FIELD_TYPES */
export const JSON_FIELD_TYPES: readonly VarType[] = [
  'string',
  'number',
  'boolean',
  'array[string]',
  'array[number]',
  'object',
];

const STRING: VarType = 'string';

/**
 * 名字的输入掩码，结果总匹配 ^[a-z][a-z0-9_]{0,63}$ 或为空：大写转小写，其余不合法的字符丢掉，
 * 开头的数字、下划线也丢掉。
 */
export function maskFieldName(raw: string): string {
  return raw
    .toLowerCase()
    .replace(/[^a-z0-9_]/g, '')
    .replace(/^[^a-z]+/, '')
    .slice(0, FIELD_NAME_MAX_LENGTH);
}

/** 有名字的一项：字段声明、结束节点的输出 */
export type Named = Pick<FieldDecl, 'name'>;

/** 没被用过的名字：prefix_1、prefix_2…… */
export function uniqueFieldName(prefix: string, fields: readonly Named[]): string {
  const taken = new Set(fields.map((field) => field.name));
  let index = 1;
  while (taken.has(`${prefix}_${index}`)) {
    index += 1;
  }
  return `${prefix}_${index}`;
}

export function newFieldDecl(name: string, type: VarType): FieldDecl {
  return {
    name,
    type,
    label: '',
    description: '',
    required: false,
    default: null,
    options: [],
    max_length: null,
  };
}

function isStringList(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item) => typeof item === 'string');
}

/** 默认值和类型对得上；file、object 之类不给默认值 */
export function defaultFits(value: unknown, type: VarType): boolean {
  switch (type) {
    case 'string':
      return typeof value === 'string';
    case 'number':
      return typeof value === 'number';
    case 'boolean':
      return typeof value === 'boolean';
    case 'array[string]':
      return isStringList(value);
    default:
      return false;
  }
}

/** 默认值能不能在表格里填 */
export function defaultEditable(type: VarType): boolean {
  return type === 'string' || type === 'number' || type === 'boolean' || type === 'array[string]';
}

/** 换类型：可选值、最大长度只对 string，默认值对不上新类型的清掉（否则后端报 FIELD_INVALID） */
export function retypeField(field: FieldDecl, type: VarType): FieldDecl {
  const isString = type === STRING;
  const fallback: ConstValue | null = field.default ?? null;
  return {
    ...field,
    type,
    options: isString ? (field.options ?? []) : [],
    max_length: isString ? (field.max_length ?? null) : null,
    default: fallback && defaultFits(fallback.value, type) ? fallback : null,
  };
}

export type NameProblem = 'duplicate' | 'reserved';

/** 就地标红的名字：保留名，以及和前面重名的（同后端，重名报在后出现的那个上）；键是下标 */
export function nameProblems(
  fields: readonly Named[],
  reserved: readonly string[],
): Map<number, NameProblem> {
  const problems = new Map<number, NameProblem>();
  const seen = new Set<string>();
  fields.forEach((field, index) => {
    if (!field.name) {
      return;
    }
    if (reserved.includes(field.name)) {
      problems.set(index, 'reserved');
    } else if (seen.has(field.name)) {
      problems.set(index, 'duplicate');
    }
    seen.add(field.name);
  });
  return problems;
}

/** 可选值：去重、截断到上限，空的丢掉 */
export function cleanOptions(values: readonly string[]): string[] {
  const kept = values
    .map((value) => value.trim().slice(0, FIELD_OPTION_MAX_LENGTH))
    .filter(Boolean);
  return [...new Set(kept)].slice(0, FIELD_OPTIONS_MAX);
}
