/** 没有值时显示的占位符 */
export const EMPTY_VALUE = '—';

const UNIT_STEP = 1024;
const UNITS = ['B', 'KB', 'MB', 'GB'] as const;
/** 够三位数就不带小数 */
const WHOLE_FROM = 100;
const SHORT_HASH_LENGTH = 12;

function pad(value: number): string {
  return String(value).padStart(2, '0');
}

/** 后端给的是 UTC 的 ISO 8601，按浏览器的时区显示，如 2026-12-23 14:03 */
export function formatTime(value: string | null | undefined): string {
  if (!value) {
    return EMPTY_VALUE;
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  const day = `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
  return `${day} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

/** 如 482 KB、1.2 MB */
export function formatBytes(size: number | null | undefined): string {
  if (size === null || size === undefined) {
    return EMPTY_VALUE;
  }
  let value = size;
  let unit = 0;
  while (value >= UNIT_STEP && unit < UNITS.length - 1) {
    value /= UNIT_STEP;
    unit += 1;
  }
  const digits = unit === 0 || value >= WHOLE_FROM ? 0 : 1;
  return `${value.toFixed(digits)} ${UNITS[unit]}`;
}

/** 哈希只显示开头一段，完整的放在悬停提示和复制里 */
export function shortHash(hash: string): string {
  return hash.slice(0, SHORT_HASH_LENGTH);
}
