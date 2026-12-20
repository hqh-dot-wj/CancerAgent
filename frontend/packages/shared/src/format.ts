/** 没有值时界面显示的占位符 */
export const EMPTY_VALUE = '—';

function pad(value: number): string {
  return String(value).padStart(2, '0');
}

type DateInput = string | Date | null | undefined;

/** 空值返回 null；解析不了返回原字符串；否则返回 Date */
function toDate(value: DateInput): Date | string | null {
  if (value === null || value === undefined || value === '') {
    return null;
  }
  const date = value instanceof Date ? value : new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date;
}

function datePart(date: Date): string {
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

/**
 * 后端时间统一是 UTC ISO 8601；界面按浏览器时区显示到秒，如 2026-12-20 14:03:09。
 * 空值显示 EMPTY_VALUE，解析不了的原样返回。
 */
export function formatDateTime(value: DateInput): string {
  const date = toDate(value);
  if (!(date instanceof Date)) {
    return date ?? EMPTY_VALUE;
  }
  const time = `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
  return `${datePart(date)} ${time}`;
}

/** 只显示日期，如 2026-12-20；规则同 formatDateTime */
export function formatDate(value: DateInput): string {
  const date = toDate(value);
  return date instanceof Date ? datePart(date) : (date ?? EMPTY_VALUE);
}
