import type {
  FunctionDraftIn,
  FunctionDraftOut,
  MemoryMb,
  SchemaIssueOut,
} from '@/api/toolFunctions';
import { i18n } from '@/plugins/i18n';
import { stableJson } from '../detail/operationDiff';

/**
 * 函数工具「代码」页签的表单（docs/design/executor-v1.md 10.1–10.4）：纯函数，不依赖 Vue。
 * - 三份 schema 在编辑器里是 JSON 原文，提交前解析；参数、配置 schema 留空按 {}，输出 schema 留空是 null；
 * - 有没有改动按内容比：schema 按解析后的值比（只差格式、键的顺序不算改了），说明、操作名去掉首尾空白再比；
 * - 后端的 issues（path 是相对请求体的 JSON Pointer）按第一段分到字段，其余部分是字段内的 Pointer。
 */

/** 上限同后端 app/toolhub/function_tables.py */
export const OPERATION_MAX_LENGTH = 64;
export const FUNCTION_DESCRIPTION_MAX_LENGTH = 1024;
/** 代码最多 256 KiB：后端按 UTF-8 字节数算，编辑器先按字符数挡一道 */
export const SOURCE_MAX_LENGTH = 262144;
/** schema 编辑器的字符上限，只为挡住误粘贴的大段内容；结构的上限由后端查 */
export const SCHEMA_MAX_LENGTH = 65536;
export const DOMAINS_MAX = 20;
export const DOMAIN_MAX_LENGTH = 253;
export const NOTE_MAX_LENGTH = 200;
const MEMORY_SMALL: MemoryMb = 256;
const MEMORY_MEDIUM: MemoryMb = 512;
const MEMORY_LARGE: MemoryMb = 1024;
/** 资源档（executor-v1.md 5.2），默认 256 */
export const MEMORY_TIERS: readonly MemoryMb[] = [MEMORY_SMALL, MEMORY_MEDIUM, MEMORY_LARGE];
export const MEMORY_DEFAULT: MemoryMb = MEMORY_SMALL;
const JSON_INDENT = 2;

/** 草稿的字段，名字同请求体的键（也是 issues 路径的第一段） */
export const DRAFT_FIELDS = [
  'operation',
  'description',
  'source',
  'input_schema',
  'output_schema',
  'config_schema',
  'allowed_domains',
  'memory_mb',
  'side_effect',
] as const;

export type DraftField = (typeof DRAFT_FIELDS)[number];
export type SchemaField = Extract<DraftField, 'input_schema' | 'output_schema' | 'config_schema'>;
export const SCHEMA_FIELDS: readonly SchemaField[] = [
  'input_schema',
  'output_schema',
  'config_schema',
];

export interface DraftForm {
  operation: string;
  description: string;
  source: string;
  /** 三份 schema 的 JSON 原文 */
  input_schema: string;
  output_schema: string;
  config_schema: string;
  allowed_domains: string[];
  memory_mb: MemoryMb;
  side_effect: boolean;
}

/** 一条问题：field 为 null 时对不上字段，pointer 是原路径 */
export interface FieldIssue {
  field: DraftField | null;
  /** 字段内的 JSON Pointer；"" 是整个字段 */
  pointer: string;
  message: string;
}

type JsonObject = Record<string, unknown>;
type Parsed = { ok: true; value: JsonObject | null } | { ok: false; message: string };

const FIELD_BY_KEY: ReadonlyMap<string, DraftField> = new Map(
  DRAFT_FIELDS.map((field) => [field, field]),
);

/** 操作名的输入掩码：转小写，只留字母、数字、下划线，开头的数字和下划线丢掉 */
export function maskOperation(raw: string): string {
  return raw
    .toLowerCase()
    .replace(/[^a-z0-9_]/g, '')
    .replace(/^[^a-z]+/, '')
    .slice(0, OPERATION_MAX_LENGTH);
}

export function memoryOf(value: number): MemoryMb {
  return MEMORY_TIERS.find((tier) => tier === value) ?? MEMORY_SMALL;
}

export function isJsonObject(value: unknown): value is JsonObject {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** 编辑器里显示的原文：缩进 2，键按后端给的顺序 */
export function jsonText(value: object | null | undefined): string {
  return value === null || value === undefined ? '' : JSON.stringify(value, null, JSON_INDENT);
}

export function draftFormOf(draft: FunctionDraftOut): DraftForm {
  return {
    operation: draft.operation,
    description: draft.description,
    source: draft.source,
    input_schema: jsonText(draft.input_schema),
    output_schema: jsonText(draft.output_schema),
    config_schema: jsonText(draft.config_schema),
    allowed_domains: [...draft.allowed_domains],
    memory_mb: memoryOf(draft.memory_mb),
    side_effect: draft.side_effect,
  };
}

/** 一份 JSON 对象的原文；留空时 nullable 的是 null，否则是 {} */
export function parseJsonObject(text: string, nullable = false): Parsed {
  const trimmed = text.trim();
  if (trimmed === '') {
    return { ok: true, value: nullable ? null : {} };
  }
  let value: unknown;
  try {
    value = JSON.parse(trimmed);
  } catch {
    return { ok: false, message: i18n.global.t('tools.function.jsonInvalid') };
  }
  return isJsonObject(value)
    ? { ok: true, value }
    : { ok: false, message: i18n.global.t('tools.function.jsonNotObject') };
}

function schemaKey(text: string, nullable: boolean): string {
  const parsed = parseJsonObject(text, nullable);
  return parsed.ok ? stableJson(parsed.value) : `invalid:${text}`;
}

/** 比较用的指纹：两份表单的指纹相同就算没有改动 */
export function formKey(form: DraftForm): string {
  return JSON.stringify([
    form.operation.trim(),
    form.description.trim(),
    form.source,
    schemaKey(form.input_schema, false),
    schemaKey(form.output_schema, true),
    schemaKey(form.config_schema, false),
    form.allowed_domains,
    form.memory_mb,
    form.side_effect,
  ]);
}

export function draftKey(draft: FunctionDraftOut): string {
  return formKey(draftFormOf(draft));
}

/** 提交用的请求体；有 schema 不是合法的 JSON 对象时 body 为 null，问题挂在那个字段上 */
export function draftPayload(form: DraftForm): {
  body: FunctionDraftIn | null;
  issues: FieldIssue[];
} {
  const input = parseJsonObject(form.input_schema);
  const output = parseJsonObject(form.output_schema, true);
  const config = parseJsonObject(form.config_schema);
  if (!input.ok || !output.ok || !config.ok) {
    const parsed: [SchemaField, Parsed][] = [
      ['input_schema', input],
      ['output_schema', output],
      ['config_schema', config],
    ];
    const issues = parsed.flatMap(([field, result]) =>
      result.ok ? [] : [{ field, pointer: '', message: result.message }],
    );
    return { body: null, issues };
  }
  const body: FunctionDraftIn = {
    operation: form.operation.trim(),
    description: form.description.trim(),
    source: form.source,
    input_schema: input.value ?? {},
    output_schema: output.value,
    config_schema: config.value ?? {},
    allowed_domains: [...form.allowed_domains],
    memory_mb: form.memory_mb,
    side_effect: form.side_effect,
  };
  return { body, issues: [] };
}

/** "/input_schema/properties/x" → { head: "input_schema", rest: "/properties/x" } */
export function splitPointer(path: string): { head: string; rest: string } {
  const [, head = '', ...rest] = path.split('/');
  return { head, rest: rest.length > 0 ? `/${rest.join('/')}` : '' };
}

export function fieldIssueOf(issue: SchemaIssueOut): FieldIssue {
  const { head, rest } = splitPointer(issue.path);
  const field = FIELD_BY_KEY.get(head) ?? null;
  return field
    ? { field, pointer: rest, message: issue.message }
    : { field: null, pointer: issue.path, message: issue.message };
}

/** 字段下列出的一行：有字段内的路径时写在前面 */
export function issueText(issue: Pick<FieldIssue, 'pointer' | 'message'>): string {
  return issue.pointer
    ? i18n.global.t('tools.function.issue', { path: issue.pointer, message: issue.message })
    : issue.message;
}

/** 后端的问题：除了这几个字段，其余的（对不上字段、或字段本身没有 Pointer 可标）照样按字段列 */
export function issuesFor(issues: readonly FieldIssue[], field: DraftField | null): FieldIssue[] {
  return issues.filter((issue) => issue.field === field);
}
