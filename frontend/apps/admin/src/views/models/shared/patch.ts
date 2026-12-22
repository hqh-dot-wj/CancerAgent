/**
 * 编辑弹窗只提交改过的字段（修改接口是 PATCH：不传 = 不改，可空字段传 null = 清空，
 * 见 docs/design/model-hub-v2.md 第 6.1 节）。
 *
 * 用法：同一个函数把「打开时的表单」和「现在的表单」各整理成一份完整的请求体，
 * changedFields 只留下两份里值不同的字段。值为 undefined 的项表示这一项不能提交
 * （如必填的数字被清空），不带上。
 */

function sortedObject(item: unknown): unknown {
  if (item === null || typeof item !== 'object' || Array.isArray(item)) {
    return item;
  }
  const entries = Object.entries(item as Record<string, unknown>);
  return Object.fromEntries(entries.sort(([a], [b]) => a.localeCompare(b)));
}

/** 对象按键排序后序列化：键的先后不同不算改动 */
function stableJson(value: unknown): string {
  return JSON.stringify(value, (_key, item: unknown) => sortedObject(item)) ?? 'undefined';
}

export function sameValue(a: unknown, b: unknown): boolean {
  return stableJson(a) === stableJson(b);
}

export function changedFields<T extends object>(before: T, after: T): Partial<T> {
  const changes: Partial<T> = {};
  for (const key of Object.keys(after) as (keyof T)[]) {
    const value = after[key];
    if (value !== undefined && !sameValue(value, before[key])) {
      changes[key] = value;
    }
  }
  return changes;
}

export function hasChanges(changes: object): boolean {
  return Object.keys(changes).length > 0;
}
