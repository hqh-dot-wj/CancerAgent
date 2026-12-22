import type { ConfigPath, GraphOp } from '../dsl/graph';
import type { NodeOutput } from '../dsl/nodeIo';
import type { AnyNode, ErrorPolicy, JsonValue, RetryPolicy, VarType } from '../dsl/types';
import type { RequiredIntBound } from './bounds';
import { defaultEditable } from './fieldDecl';

/**
 * 错误策略（agent-v1.md 第 2.8、28.1 节，admin-agent-v1.md 第 4.10 节）的就地规则：
 * - 「终止运行」又不重试是默认值，不写 error_policy（为 null）；
 * - 重试 1–3 次、间隔 100–5000 毫秒，打开时取后端的默认值（2 次、1000 毫秒）；
 * - 「输出默认值」时 default_output 必填，可以是空对象（输出全为 null）；键是节点的输出名，值是常量，
 *   留空即 null（不写这个键）。问题分类的 class_id 必填，切过来时先填第一个类别；
 * - 换成别的方式时去掉 default_output；
 * - 文件类的输出不能是常量，不列；配置里有、输出里没有的旧键列在最后，只能删。
 * 修改都是 node.errorPolicy 操作（dsl/graph.ts）：不再走失败分支时，error 出口的线在同一步删掉。
 * 纯函数，不依赖 Vue。
 */

export type OnError = ErrorPolicy['on_error'];
export type DefaultOutput = Readonly<Record<string, JsonValue>>;

export const ON_ERROR_MODES: readonly OnError[] = ['terminate', 'default', 'fail_branch'];

// 同后端 RETRY_DEFAULT、RETRY_MAX、RETRY_INTERVAL_DEFAULT_MS、RETRY_INTERVAL_MAX_MS；下限由发布校验查
const RETRY_MAX = 3;
const RETRY_DEFAULT = 2;
const INTERVAL_MIN_MS = 100;
const INTERVAL_MAX_MS = 5000;
const INTERVAL_STEP_MS = 100;
const INTERVAL_DEFAULT_MS = 1000;

export const RETRY_TIMES: RequiredIntBound = {
  min: 1,
  max: RETRY_MAX,
  step: 1,
  fallback: RETRY_DEFAULT,
};

export const RETRY_INTERVAL: RequiredIntBound = {
  min: INTERVAL_MIN_MS,
  max: INTERVAL_MAX_MS,
  step: INTERVAL_STEP_MS,
  fallback: INTERVAL_DEFAULT_MS,
};

/** 问题分类按 class_id 走出口：它的默认值从类别里选 */
export const CLASS_ID_OUTPUT = 'class_id';

const FILE_TYPES: ReadonlySet<VarType> = new Set<VarType>(['file', 'array[file]']);

/** 默认值的一项 */
export interface DefaultField {
  readonly name: string;
  /** 旧键（输出里已经没有）为 null */
  readonly type: VarType | null;
  /** 输出里已经没有：只能删 */
  readonly extra: boolean;
}

export function errorPolicyOp(nodeId: string, path: ConfigPath, value: unknown): GraphOp {
  return { type: 'node.errorPolicy', nodeId, path, value };
}

/** 只写用得到的键；终止运行又不重试时为 null */
function compose(
  onError: OnError,
  retry: RetryPolicy | null,
  defaults: DefaultOutput | null,
): ErrorPolicy | null {
  if (onError === 'terminate' && retry === null) {
    return null;
  }
  return {
    on_error: onError,
    ...(retry ? { retry } : {}),
    ...(onError === 'default' ? { default_output: { ...defaults } } : {}),
  };
}

/** 打开或关掉重试；打开时用之前的设置，没有时取默认值 */
export function withRetry(policy: ErrorPolicy | null, enabled: boolean): ErrorPolicy | null {
  const fresh = { max_retries: RETRY_TIMES.fallback, interval_ms: RETRY_INTERVAL.fallback };
  const retry = enabled ? (policy?.retry ?? fresh) : null;
  return compose(policy?.on_error ?? 'terminate', retry, policy?.default_output ?? null);
}

/** 换处理方式：换到「输出默认值」时沿用已填的，没有时用 initial */
export function withOnError(
  policy: ErrorPolicy | null,
  onError: OnError,
  initial: DefaultOutput,
): ErrorPolicy | null {
  return compose(onError, policy?.retry ?? null, policy?.default_output ?? initial);
}

/** 切到「输出默认值」时先填的：问题分类填第一个类别，其余为空对象 */
export function initialDefaults(node: AnyNode): DefaultOutput {
  if (node.type !== 'question_classifier') {
    return {};
  }
  const first = node.config?.classes?.[0]?.id;
  return first ? { [CLASS_ID_OUTPUT]: first } : {};
}

/** 默认值的各项：节点的输出（文件类不列）按顺序，再是配置里多出来的旧键 */
export function defaultFields(
  outputs: readonly NodeOutput[],
  current: DefaultOutput | null | undefined,
): DefaultField[] {
  const declared = outputs
    .filter((output) => output.type === null || !FILE_TYPES.has(output.type))
    .map((output) => ({ name: output.name, type: output.type, extra: false }));
  const names = new Set(outputs.map((output) => output.name));
  const extras = Object.keys(current ?? {})
    .filter((name) => !names.has(name))
    .map((name) => ({ name, type: null, extra: true }));
  return [...declared, ...extras];
}

/** 两份错误策略一样（都按 JSON 比）：一样时不发操作 */
export function samePolicy(a: ErrorPolicy | null | undefined, b: ErrorPolicy | null | undefined) {
  return JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
}

// ---------------------------------------------------------------- JSON 写的默认值

/** 这种类型的默认值用 JSON 写：对象、文本列表以外的数组，以及推不出类型的旧键 */
export function jsonTyped(type: VarType | null): boolean {
  return type === null || !defaultEditable(type);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

const ELEMENT_FITS: Readonly<Partial<Record<VarType, (item: unknown) => boolean>>> = {
  'array[string]': (item) => typeof item === 'string',
  'array[number]': (item) => typeof item === 'number',
  'array[boolean]': (item) => typeof item === 'boolean',
  'array[object]': isRecord,
};

/** 值和输出的类型对得上；推不出类型的不查 */
export function fitsType(value: unknown, type: VarType | null): boolean {
  if (type === null) {
    return true;
  }
  if (type === 'object') {
    return isRecord(value);
  }
  const element = ELEMENT_FITS[type];
  if (element) {
    return Array.isArray(value) && value.every(element);
  }
  return typeof value === type;
}

export type ParsedDefault =
  | { readonly ok: true; readonly value: JsonValue | undefined }
  | { readonly ok: false; readonly reason: 'invalidJson' | 'typeMismatch' };

/** 解析 JSON 写的默认值：空着是没有默认值（undefined，删掉这个键） */
export function parseDefault(text: string, type: VarType | null): ParsedDefault {
  if (text.trim() === '') {
    return { ok: true, value: undefined };
  }
  let value: JsonValue;
  try {
    value = JSON.parse(text) as JsonValue;
  } catch {
    return { ok: false, reason: 'invalidJson' };
  }
  return fitsType(value, type) ? { ok: true, value } : { ok: false, reason: 'typeMismatch' };
}

/** JSON 写的默认值的原文：没有时为空串 */
export function defaultText(value: unknown): string {
  return value === undefined || value === null ? '' : JSON.stringify(value, null, 2);
}
