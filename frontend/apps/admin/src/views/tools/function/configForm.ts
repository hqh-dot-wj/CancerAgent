import type { SchemaIssueOut } from '@/api/toolFunctions';
import { pointerSegments } from '@/components/code/jsonPointer';
import { i18n } from '@/plugins/i18n';
import { isJsonObject } from './functionForm';

/**
 * 按 config_schema 生成的配置表单（docs/design/executor-v1.md 10.4）：工具级的配置卡片、绑定弹窗、
 * 试运行共用。纯函数，不依赖 Vue。
 * - 每个属性一项：string 是输入框，number、integer 是数字框，boolean 是开关；标 x-secret 的是密钥；
 * - 必填：在 required 里且没有 default（同后端）；
 * - 非密钥的值：空的字符串、数字不提交，开关总有值；
 * - 密钥只写不读：输入框里只有这次新填的值，空的不提交（不改），已经填了的显示提示。
 */

export type ConfigKind = 'string' | 'number' | 'integer' | 'boolean';
export type ConfigValue = string | number | boolean;

export interface ConfigItem {
  name: string;
  kind: ConfigKind;
  /** title，没写时用属性名 */
  label: string;
  description: string;
  secret: boolean;
  required: boolean;
  defaultValue: ConfigValue | null;
}

export interface ConfigDraft {
  /** 非密钥的值；空的数字是 null */
  values: Record<string, ConfigValue | null>;
  /** 这次新填的密钥；空串是不改 */
  secrets: Record<string, string>;
}

export interface ConfigPayload {
  config: Record<string, ConfigValue>;
  secrets: Record<string, string>;
}

/** 表单上改了一项：非密钥的值，或这次新填的密钥 */
export type ConfigEdit =
  | { kind: 'value'; name: string; value: ConfigValue | null }
  | { kind: 'secret'; name: string; value: string };

/** 同后端 CONFIG_STRING_MAX_LENGTH、SECRET_VALUE_MAX_LENGTH */
export const CONFIG_STRING_MAX_LENGTH = 4096;
/** 密钥短于它时后端报 400 SECRET_TOO_SHORT */
export const SECRET_MIN_LENGTH = 8;

const KINDS: readonly ConfigKind[] = ['string', 'number', 'integer', 'boolean'];
/** issues 里指向配置项的路径的第一段：/config/<名字>、/secrets/<名字> */
const CONFIG_HEADS: ReadonlySet<string> = new Set(['config', 'secrets']);

function kindOf(value: unknown): ConfigKind | null {
  return KINDS.find((kind) => kind === value) ?? null;
}

/** 合这一项类型的值；不合的当作没有 */
export function scalarOf(value: unknown, kind: ConfigKind): ConfigValue | null {
  if (kind === 'boolean') {
    return typeof value === 'boolean' ? value : null;
  }
  if (kind === 'string') {
    return typeof value === 'string' ? value : null;
  }
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function textOf(value: unknown): string {
  return typeof value === 'string' ? value.trim() : '';
}

function itemOf(name: string, spec: unknown, required: ReadonlySet<string>): ConfigItem | null {
  const kind = isJsonObject(spec) ? kindOf(spec.type) : null;
  if (!isJsonObject(spec) || kind === null) {
    return null;
  }
  return {
    name,
    kind,
    label: textOf(spec.title) || name,
    description: textOf(spec.description),
    secret: kind === 'string' && spec['x-secret'] === true,
    required: required.has(name) && !('default' in spec),
    defaultValue: scalarOf(spec.default, kind),
  };
}

/** config_schema 的各项，按 properties 的顺序；认不出的属性跳过 */
export function configItems(schema: unknown): ConfigItem[] {
  if (!isJsonObject(schema) || !isJsonObject(schema.properties)) {
    return [];
  }
  const listed = Array.isArray(schema.required) ? schema.required : [];
  const required = new Set(listed.filter((name): name is string => typeof name === 'string'));
  return Object.entries(schema.properties).flatMap(([name, spec]) => {
    const item = itemOf(name, spec, required);
    return item ? [item] : [];
  });
}

function initialValue(item: ConfigItem, current: unknown): ConfigValue | null {
  const value = scalarOf(current, item.kind);
  if (value !== null) {
    return value;
  }
  if (item.kind === 'boolean') {
    return item.defaultValue ?? false;
  }
  return item.kind === 'string' ? '' : null;
}

/** 表单的初值：已有的值；没有时开关取默认值（没有默认值是关），其余留空，默认值做占位文字 */
export function configDraftOf(
  items: readonly ConfigItem[],
  config: Readonly<Record<string, unknown>> = {},
): ConfigDraft {
  const draft: ConfigDraft = { values: {}, secrets: {} };
  for (const item of items) {
    if (item.secret) {
      draft.secrets[item.name] = '';
    } else {
      draft.values[item.name] = initialValue(item, config[item.name]);
    }
  }
  return draft;
}

/**
 * 配置重新取回来（保存过、换了版本、别人改了）以后的表单：和原来的初值 base 比改过的项留着，其余用新取的；
 * 新增的、换了类型的项从新 schema 的初值开始。
 */
export function rebasedDraft(
  items: readonly ConfigItem[],
  config: Readonly<Record<string, unknown>> | undefined,
  draft: ConfigDraft,
  base: ConfigDraft,
): ConfigDraft {
  const edited = Object.entries(draft.values).filter(
    ([name, value]) => value !== base.values[name],
  );
  const next = configDraftOf(items, { ...config, ...Object.fromEntries(edited) });
  for (const name of Object.keys(next.secrets)) {
    next.secrets[name] = draft.secrets[name] ?? '';
  }
  return next;
}

/** 改一项后的表单；连着改几项时每次都基于上一次的结果，不会丢 */
export function withConfigEdit(draft: ConfigDraft, edit: ConfigEdit): ConfigDraft {
  return edit.kind === 'secret'
    ? { ...draft, secrets: { ...draft.secrets, [edit.name]: edit.value } }
    : { ...draft, values: { ...draft.values, [edit.name]: edit.value } };
}

/** 这一项在表单里是空的：没填的字符串、数字，没新填的密钥；开关不算空 */
export function itemEmpty(item: ConfigItem, draft: ConfigDraft): boolean {
  if (item.secret) {
    return (draft.secrets[item.name] ?? '') === '';
  }
  const value = draft.values[item.name];
  return (
    value === null || value === undefined || (typeof value === 'string' && value.trim() === '')
  );
}

/** 提交用的 config 和 secrets：只带填了的 */
export function configPayload(items: readonly ConfigItem[], draft: ConfigDraft): ConfigPayload {
  const payload: ConfigPayload = { config: {}, secrets: {} };
  for (const item of items.filter((current) => !itemEmpty(current, draft))) {
    if (item.secret) {
      payload.secrets[item.name] = draft.secrets[item.name] ?? '';
    } else {
      const value = draft.values[item.name];
      payload.config[item.name] = value ?? '';
    }
  }
  return payload;
}

/** 提交前在本地查出的问题：密钥太短。按配置项名 */
export function configErrors(
  items: readonly ConfigItem[],
  draft: ConfigDraft,
): Record<string, string> {
  const errors: Record<string, string> = {};
  for (const item of items) {
    const secret = item.secret ? (draft.secrets[item.name] ?? '') : '';
    if (secret !== '' && secret.length < SECRET_MIN_LENGTH) {
      errors[item.name] = i18n.global.t('tools.function.config.secretTooShort', {
        min: SECRET_MIN_LENGTH,
      });
    }
  }
  return errors;
}

/**
 * 接口 issues 分到配置项上：路径是 /config/<名字>、/secrets/<名字>（prefix 是请求体里更外层的路径，
 * 如 /config_override）；同一项的多条用「；」连起来。其余的原样留在 rest 里。
 */
export function configIssueErrors(
  issues: readonly SchemaIssueOut[],
  prefix = '',
): { byName: Record<string, string>; rest: SchemaIssueOut[] } {
  const byName: Record<string, string> = {};
  const rest: SchemaIssueOut[] = [];
  for (const issue of issues) {
    const path = issue.path.startsWith(prefix) ? issue.path.slice(prefix.length) : '';
    const [head = '', name = ''] = pointerSegments(path);
    if (!CONFIG_HEADS.has(head) || name === '') {
      rest.push(issue);
      continue;
    }
    byName[name] = byName[name] ? `${byName[name]}；${issue.message}` : issue.message;
  }
  return { byName, rest };
}

/**
 * 接口说缺的（FunctionConfigOut.missing）里、表单上还没填的项。开关缺就是没存过，看着是「关」也还没填，
 * 要存一次才算
 */
export function missingNames(
  items: readonly ConfigItem[],
  draft: ConfigDraft,
  missing: readonly string[],
): string[] {
  const known = new Set(missing);
  return items
    .filter((item) => known.has(item.name))
    .filter((item) => itemEmpty(item, draft) || draft.values[item.name] === false)
    .map((item) => item.name);
}
