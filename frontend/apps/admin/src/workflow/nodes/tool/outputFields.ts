import type { NodeConfigOf, VarType } from '../../dsl/types';

/**
 * 操作的输出结构 → 工具节点的 output_fields（agent-v1.md 第 3.3 节）。规则同后端
 * app/agent/dsl/tool_outputs.py，两边跑同一组共用样例 docs/api/dsl-fixtures/tool-output-fields.json：
 * 1. 根是对象（type 是 object，或者没写 type 但有 properties）时，按出现顺序取 properties 的顶层字段；
 *    根不是对象时结构化内容包成 {"value": …}，只有一个字段 value，类型按根推；
 * 2. 字段名在驼峰处断开，[A-Za-z0-9_] 以外的字符换成 _，连续的 _ 合成一个，去掉首尾的 _，转小写；
 *    转出来不以字母开头、超过 64 位、是 text 或 json、和前面的重名，或者原名超过 128 位的，跳过；
 * 3. 类型：string、integer 和 number、boolean、object；array 看 items，是这四种之一时为对应的数组类型；
 *    type 写成数组时去掉 null 后只剩一种才算；没写 type、$ref、anyOf、oneOf 的跳过，不跟随引用；
 * 4. 最多 64 个字段，多的不算。
 * 纯函数，不依赖 Vue。
 */

export type ToolOutputField = NonNullable<NodeConfigOf<'tool'>['output_fields']>[number];

/** 同后端 TOOL_OUTPUT_FIELDS_MAX */
export const TOOL_OUTPUT_FIELDS_MAX = 64;
/** 原名的长度上限，同后端 OPERATION_NAME_MAX_LENGTH；按码位数，同 Python 的 len */
export const OUTPUT_KEY_MAX_LENGTH = 128;
/** 根不是对象时唯一的字段，同后端 TOOL_WRAPPED_VALUE_KEY */
export const WRAPPED_VALUE_KEY = 'value';

/** 工具节点固定的两个输出，同后端 TOOL_RESERVED_OUTPUT_NAMES */
const RESERVED_NAMES: ReadonlySet<string> = new Set(['text', 'json']);
const NAME_PATTERN = /^[a-z][a-z0-9_]{0,63}$/;
const UPPER_RUN = /([A-Z]+)([A-Z][a-z])/g;
const LOWER_UPPER = /([a-z0-9])([A-Z])/g;
const NON_WORD = /[^A-Za-z0-9_]+/g;
const UNDERSCORES = /_+/g;
const EDGE_UNDERSCORES = /^_+|_+$/g;
const NULL_TYPE = 'null';
const ARRAY_TYPE = 'array';
const OBJECT_TYPE = 'object';

// 用 Map 查：普通对象按 type 取值会取到原型上的 constructor 之类
const SCALAR_TYPES: ReadonlyMap<unknown, VarType> = new Map<unknown, VarType>([
  ['string', 'string'],
  ['integer', 'number'],
  ['number', 'number'],
  ['boolean', 'boolean'],
  ['object', 'object'],
]);
const ARRAY_TYPES: ReadonlyMap<VarType, VarType> = new Map<VarType, VarType>([
  ['string', 'array[string]'],
  ['number', 'array[number]'],
  ['boolean', 'array[boolean]'],
  ['object', 'array[object]'],
]);

type Schema = Readonly<Record<string, unknown>>;

/** JSON 对象（Python 的 Mapping）：数组、null 不算 */
export function isSchemaObject(value: unknown): value is Schema {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** 结构化内容里的字段名对应的输出名；不能用时为 null */
export function outputName(key: string): string | null {
  if ([...key].length > OUTPUT_KEY_MAX_LENGTH) {
    return null;
  }
  const name = key
    .replace(UPPER_RUN, '$1_$2')
    .replace(LOWER_UPPER, '$1_$2')
    .replace(NON_WORD, '_')
    .replace(UNDERSCORES, '_')
    .replace(EDGE_UNDERSCORES, '')
    .toLowerCase();
  return NAME_PATTERN.test(name) && !RESERVED_NAMES.has(name) ? name : null;
}

/** schema 的 type：写成数组时去掉 null 后只剩一种才算 */
function singleType(schema: Schema): string | null {
  const raw = schema.type;
  if (typeof raw === 'string') {
    return raw;
  }
  if (!Array.isArray(raw)) {
    return null;
  }
  const kinds = raw.filter((item) => item !== NULL_TYPE);
  const [only] = kinds;
  return kinds.length === 1 && typeof only === 'string' ? only : null;
}

/** 一个字段的 schema 对应的变量类型；推不出来时为 null（工具节点的参数也按它推类型） */
export function varTypeOf(schema: unknown): VarType | null {
  if (!isSchemaObject(schema)) {
    return null;
  }
  const kind = singleType(schema);
  if (kind === ARRAY_TYPE) {
    const element = varTypeOf(schema.items);
    return element === null ? null : (ARRAY_TYPES.get(element) ?? null);
  }
  return SCALAR_TYPES.get(kind) ?? null;
}

function objectRoot(schema: Schema): boolean {
  const kind = singleType(schema);
  return kind === OBJECT_TYPE || (kind === null && isSchemaObject(schema.properties));
}

function propertyFields(properties: Schema): ToolOutputField[] {
  const fields: ToolOutputField[] = [];
  const seen = new Set<string>();
  for (const [key, schema] of Object.entries(properties)) {
    const name = outputName(key);
    const type = varTypeOf(schema);
    if (name === null || type === null || seen.has(name)) {
      continue;
    }
    seen.add(name);
    fields.push({ name, key, type });
    if (fields.length === TOOL_OUTPUT_FIELDS_MAX) {
      break;
    }
  }
  return fields;
}

/** 操作声明的输出结构对应的输出字段，顺序同 properties；没有输出结构时为空 */
export function outputFieldsOf(schema: unknown): ToolOutputField[] {
  if (!isSchemaObject(schema) || Object.keys(schema).length === 0) {
    return [];
  }
  if (!objectRoot(schema)) {
    const type = varTypeOf(schema);
    return type === null ? [] : [{ name: WRAPPED_VALUE_KEY, key: WRAPPED_VALUE_KEY, type }];
  }
  return isSchemaObject(schema.properties) ? propertyFields(schema.properties) : [];
}

/** 两组输出字段是否一样（顺序、名字、原名、类型都对得上）；发布校验按同样的口径报 TOOL_OUTPUTS_CHANGED */
export function sameOutputFields(
  left: readonly ToolOutputField[],
  right: readonly ToolOutputField[],
): boolean {
  return (
    left.length === right.length &&
    left.every((field, index) => {
      const other = right[index];
      return other?.name === field.name && other.key === field.key && other.type === field.type;
    })
  );
}
