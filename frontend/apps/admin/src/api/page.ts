import type { CursorPage } from '@/composables/useCursorList';

/** 后端 CursorPage 的原始形状：生成类型里 next_cursor、total 可以缺省或为 null */
export interface RawCursorPage<T> {
  items: T[];
  next_cursor?: string | null;
  has_more: boolean;
  total?: number | null;
  total_capped: boolean;
}

/** 收敛成列表组件要的确定形状；后端没给总数时按本页条数算 */
export function toCursorPage<T>(page: RawCursorPage<T>): CursorPage<T> {
  return {
    items: page.items,
    next_cursor: page.next_cursor ?? null,
    has_more: page.has_more,
    total: page.total ?? page.items.length,
    total_capped: page.total_capped,
  };
}
