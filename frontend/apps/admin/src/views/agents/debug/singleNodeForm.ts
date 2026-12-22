import type { NodeRefOut } from '@/api/agents';
import type { RunVariableOut, RunVariablesOut } from '@/api/agentRuns';
import type { VarType } from '@/workflow/dsl/types';

/**
 * 单节点试跑的表单（admin-agent-v1.md 第 5.6 节）：按 GET /agents/{id}/draft/nodes/{node_id}/refs 逐个生成，
 * sys.* 由服务端算，不用填。字符串用多行输入，数字用数字框，布尔用开关，其余（对象、数组、文件、
 * 推不出类型的）用 JSON 文本框。值按引用存，键是「命名空间.名字」，也是 node_inputs 的键。纯函数。
 */

export type RefFieldKind = 'text' | 'number' | 'boolean' | 'json';

export interface RefField {
  /** 「命名空间.名字」：start.query、kb_1.result */
  readonly ref: string;
  /** conv、start、节点 id、容器 id */
  readonly namespace: string;
  readonly name: string;
  readonly type: VarType | null;
  readonly kind: RefFieldKind;
}

/** 控件里的值：text 是字符串，number 是数字或 null，boolean 是布尔，json 是 JSON 原文 */
export type RefValues = Record<string, unknown>;

const KIND_OF: Partial<Record<VarType, RefFieldKind>> = {
  string: 'text',
  number: 'number',
  boolean: 'boolean',
};

/** 「kb_1.result」→ kb_1、result；名字里不会有点，按第一个点分 */
export function splitRef(ref: string): { namespace: string; name: string } {
  const dot = ref.indexOf('.');
  return dot === -1
    ? { namespace: ref, name: '' }
    : { namespace: ref.slice(0, dot), name: ref.slice(dot + 1) };
}

/** 要手填的引用，按接口给的顺序（配置里第一次出现的先后） */
export function refFields(refs: readonly NodeRefOut[]): RefField[] {
  return refs
    .filter((ref) => ref.source !== 'sys')
    .map((ref) => ({
      ref: ref.ref,
      ...splitRef(ref.ref),
      type: ref.type,
      kind: (ref.type && KIND_OF[ref.type]) ?? 'json',
    }));
}

function emptyValue(kind: RefFieldKind): unknown {
  switch (kind) {
    case 'number':
      return null;
    case 'boolean':
      return false;
    default:
      return '';
  }
}

function variableOf(pool: RunVariablesOut, field: RefField): RunVariableOut | undefined {
  const group = field.namespace === 'conv' ? pool.conv : (pool.nodes[field.namespace] ?? []);
  return group.find((variable) => variable.name === field.name);
}

/** 变量池里的值换成控件里的值；为 null、类型对不上时为 undefined（不填） */
function controlValue(kind: RefFieldKind, value: unknown): unknown {
  if (value === null || value === undefined) {
    return undefined;
  }
  switch (kind) {
    case 'text':
      return typeof value === 'string' ? value : undefined;
    case 'number':
      return typeof value === 'number' ? value : undefined;
    case 'boolean':
      return typeof value === 'boolean' ? value : undefined;
    default:
      return JSON.stringify(value, null, 2);
  }
}

/** 先填的值：上一次运行的变量池里有、没截断的填进去，其余留空 */
export function prefillValues(
  fields: readonly RefField[],
  pool: RunVariablesOut | null,
): RefValues {
  return Object.fromEntries(
    fields.map((field) => {
      const variable = pool ? variableOf(pool, field) : undefined;
      const filled =
        variable && !variable.truncated ? controlValue(field.kind, variable.value) : undefined;
      return [field.ref, filled ?? emptyValue(field.kind)];
    }),
  );
}

/** JSON 原文解析不了；空着不算 */
export function jsonInvalid(text: unknown): boolean {
  if (typeof text !== 'string' || text.trim() === '') {
    return false;
  }
  try {
    JSON.parse(text);
    return false;
  } catch {
    return true;
  }
}

/** 一项要发出去的值：没填的不带（服务端当作 null）；JSON 原文按解析出的值发 */
function inputOf(field: RefField, value: unknown): { value: unknown } | null {
  if (field.kind === 'boolean') {
    return { value: value === true };
  }
  if (field.kind === 'json') {
    return typeof value === 'string' && value.trim() !== '' ? { value: JSON.parse(value) } : null;
  }
  return value === null || value === undefined || value === '' ? null : { value };
}

/** node_inputs；有 JSON 解析不了时为 null（先用 jsonInvalid 就地标红，不提交） */
export function collectNodeInputs(
  fields: readonly RefField[],
  values: RefValues,
): Record<string, unknown> | null {
  if (fields.some((field) => field.kind === 'json' && jsonInvalid(values[field.ref]))) {
    return null;
  }
  const inputs: Record<string, unknown> = {};
  for (const field of fields) {
    const input = inputOf(field, values[field.ref]);
    if (input) {
      inputs[field.ref] = input.value;
    }
  }
  return inputs;
}
