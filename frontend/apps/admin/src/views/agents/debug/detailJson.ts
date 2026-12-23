/**
 * 步骤详情的 detail、节点的输出是后端写的 JSON，没有生成的类型：逐个字段按类型取，对不上的当作没有。
 */

export type Json = Readonly<Record<string, unknown>>;

export function recordOf(value: unknown): Json | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Json)
    : null;
}

/** 有内容的字符串；空串当作没有 */
export function textOf(value: unknown): string | null {
  return typeof value === 'string' && value !== '' ? value : null;
}

/** 字符串，别的当作空串 */
export function stringOf(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

export function numberOf(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}
