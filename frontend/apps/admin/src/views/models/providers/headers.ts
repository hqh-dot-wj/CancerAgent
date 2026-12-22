/**
 * 自定义请求头的键值对（纯函数）。鉴权方式为 custom_headers 时它就是凭据，至少要有一个；
 * 其他鉴权方式下是可选的附加请求头。后端加密保存，详情接口不返回。
 */

export const HEADER_NAME_MAX_LENGTH = 128;
export const HEADER_VALUE_MAX_LENGTH = 4096;

/** HTTP 头名称只能是 token 字符（RFC 9110）：字母、数字和 !#$%&'*+-.^_`|~ */
const HEADER_NAME_DISALLOWED = /[^!#$%&'*+\-.^_`|~0-9A-Za-z]/g;

export interface HeaderRow {
  name: string;
  value: string;
}

export function emptyHeader(): HeaderRow {
  return { name: '', value: '' };
}

/** 输入时去掉名称里不允许的字符（空格、冒号、中文等） */
export function sanitizeHeaderName(value: string): string {
  return value.replace(HEADER_NAME_DISALLOWED, '');
}

/** required：一个都没有；incomplete：有一行只填了名称或值；duplicate：名称重复（不分大小写） */
export type HeadersIssue = 'required' | 'incomplete' | 'duplicate' | '';

function filled(row: HeaderRow): boolean {
  return row.name.trim() !== '' && row.value.trim() !== '';
}

function blank(row: HeaderRow): boolean {
  return row.name.trim() === '' && row.value.trim() === '';
}

export function headersIssue(rows: readonly HeaderRow[], required: boolean): HeadersIssue {
  if (rows.some((row) => !filled(row) && !blank(row))) {
    return 'incomplete';
  }
  const names = rows.filter(filled).map((row) => row.name.trim().toLowerCase());
  if (new Set(names).size < names.length) {
    return 'duplicate';
  }
  return required && names.length === 0 ? 'required' : '';
}

/** 提交用的对象：只带名称和值都填了的行；一行都没有时为 undefined */
export function headersOf(rows: readonly HeaderRow[]): Record<string, string> | undefined {
  const entries = rows.filter(filled).map((row) => [row.name.trim(), row.value.trim()]);
  return entries.length > 0 ? Object.fromEntries(entries) : undefined;
}
