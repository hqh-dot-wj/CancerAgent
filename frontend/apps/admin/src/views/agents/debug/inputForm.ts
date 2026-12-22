import type { FieldDecl, Graph, NodeOf } from '@/workflow/dsl/types';

/**
 * 调试表单（admin-agent-v1.md 第 5.4 节）：按开始节点的输入声明生成，值按字段名存。
 * 开始节点的输入只有 string、number、boolean、array[string] 四种（后端 START_INPUT_TYPES）。
 */

export type InputValues = Record<string, unknown>;

/** 开始节点声明的输入；图还没加载完时为空 */
export function startFields(graph: Graph | null | undefined): FieldDecl[] {
  const start = (graph?.nodes ?? []).find((node): node is NodeOf<'start'> => node.type === 'start');
  return start?.config?.inputs ?? [];
}

/** 字段的显示名：label，没有时用 name（和后端错误说明里写的一致） */
export function fieldLabel(field: FieldDecl): string {
  return field.label || field.name;
}

/** 值和字段的类型对得上（改了字段类型后，旧值不能再用） */
function fits(field: FieldDecl, value: unknown): boolean {
  switch (field.type) {
    case 'number':
      return value === null || typeof value === 'number';
    case 'boolean':
      return typeof value === 'boolean';
    case 'array[string]':
      return Array.isArray(value) && value.every((item) => typeof item === 'string');
    default:
      return typeof value === 'string';
  }
}

function emptyValue(field: FieldDecl): unknown {
  switch (field.type) {
    case 'number':
      return null;
    case 'boolean':
      return false;
    case 'array[string]':
      return [];
    default:
      return '';
  }
}

function initialValue(field: FieldDecl): unknown {
  const fallback = field.default?.value;
  return fallback !== null && fallback !== undefined && fits(field, fallback)
    ? fallback
    : emptyValue(field);
}

/** 字段变了以后的值：已填的、类型还对得上的保留，新字段用声明的默认值，删掉的字段不带 */
export function syncValues(fields: readonly FieldDecl[], current: InputValues): InputValues {
  return Object.fromEntries(
    fields.map((field) => {
      const value = current[field.name];
      return [field.name, value !== undefined && fits(field, value) ? value : initialValue(field)];
    }),
  );
}

function blank(value: unknown): boolean {
  return (
    value === null ||
    value === undefined ||
    value === '' ||
    (Array.isArray(value) && value.length === 0)
  );
}

/** 要发出去的输入：没填的不带，由服务端按声明取默认值，或报缺少必填输入 */
export function collectInputs(fields: readonly FieldDecl[], values: InputValues): InputValues {
  return Object.fromEntries(
    fields
      .filter((field) => !blank(values[field.name]))
      .map((field) => [field.name, values[field.name]]),
  );
}

/**
 * 400 RUN_INPUT_INVALID 的 detail 里写的是字段的显示名（「缺少必填输入：主题」「人数 应为数字」），
 * 按它找出是哪个字段；几个都对得上时取最长的（「名称」和「产品名称」）。对不上时为 null。
 */
export function matchInputField(detail: string, fields: readonly FieldDecl[]): string | null {
  let best: FieldDecl | null = null;
  for (const field of fields) {
    const label = fieldLabel(field);
    if (detail.includes(label) && label.length > (best ? fieldLabel(best).length : 0)) {
      best = field;
    }
  }
  return best?.name ?? null;
}
