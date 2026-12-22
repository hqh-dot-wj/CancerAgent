/**
 * 版本对比里值的显示（admin-agent-v1.md 第 6 节）：纯函数，VersionDiff 的字段行按它写前后值。
 */

/** 值的显示文本超过这么多个字符（按码位数，不切开代理对）时折叠 */
export const FOLD_LENGTH = 200;

/** 折叠后末尾接的省略号 */
const ELLIPSIS = '…';

/**
 * 一个值的显示文本：没有值（缺项或 null）时为 null，界面写占位符；字符串原样（保留换行），
 * 空串写成 ""，免得和没有值混在一起；其余按格式化的 JSON。
 */
export function valueText(value: unknown): string | null {
  if (value === undefined || value === null) {
    return null;
  }
  if (typeof value === 'string') {
    return value === '' ? '""' : value;
  }
  if (typeof value === 'object') {
    return JSON.stringify(value, null, 2);
  }
  return String(value);
}

/** 一项改动两侧的显示文本；两侧写出来一样（如 "1" 和 1）时都按 JSON 写，看得出类型变了 */
export function changeTexts(before: unknown, after: unknown): [string | null, string | null] {
  const beforeText = valueText(before);
  const afterText = valueText(after);
  if (beforeText !== null && beforeText === afterText) {
    return [JSON.stringify(before), JSON.stringify(after)];
  }
  return [beforeText, afterText];
}

/** 超过 FOLD_LENGTH 个字符时折叠后显示的文本：前 FOLD_LENGTH 个字符加省略号；不用折叠时为 null */
export function foldedText(text: string): string | null {
  const chars = Array.from(text);
  return chars.length > FOLD_LENGTH ? `${chars.slice(0, FOLD_LENGTH).join('')}${ELLIPSIS}` : null;
}
