/** 单个查询参数值：undefined、null、空串表示「不传」 */
export type QueryValue = string | number | boolean | null | undefined;

/** 查询参数：数组按同名参数重复追加（?a=1&a=2） */
export type QueryParams = Readonly<Record<string, QueryValue | readonly QueryValue[]>>;

function isList(value: QueryValue | readonly QueryValue[]): value is readonly QueryValue[] {
  return Array.isArray(value);
}

function appendValue(search: URLSearchParams, key: string, value: QueryValue): void {
  if (value === undefined || value === null || value === '') {
    return;
  }
  search.append(key, String(value));
}

/**
 * 构造查询串，跳过 undefined / null / 空串，便于把筛选条件原样传进来。
 * 有参数时返回「?a=1&b=2」，没有时返回空串。布尔值保留（false 也是有效筛选）。
 */
export function buildQuery(params: QueryParams): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    const values = isList(value) ? value : [value];
    for (const item of values) {
      appendValue(search, key, item);
    }
  }
  const text = search.toString();
  return text ? `?${text}` : '';
}
