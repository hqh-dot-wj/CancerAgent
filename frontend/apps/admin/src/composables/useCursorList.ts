import { shallowReactive } from 'vue';

/** 后端列表统一的游标分页结构（app/core/pagination.py 的 CursorPage） */
export interface CursorPage<T> {
  items: T[];
  next_cursor: string | null;
  has_more: boolean;
  /** 总数，最多数到 10000；超过时 total_capped 为 true */
  total: number;
  total_capped: boolean;
}

/** 取数函数：cursor 为 undefined 时取第一页；筛选条件由调用方闭包带进去 */
export type CursorFetcher<T> = (cursor?: string) => Promise<CursorPage<T>>;

/**
 * 游标列表的响应式状态（不要解构，直接用 list.items、list.loading）。
 * 上一页靠前端游标栈：栈里依次是各页的 cursor。
 */
export interface CursorList<T> {
  readonly items: T[];
  readonly loading: boolean;
  /** 最近一次加载的错误；成功或重新加载时清空 */
  readonly error: unknown;
  readonly total: number;
  readonly totalCapped: boolean;
  /** 当前页序号，从 0 开始 */
  readonly pageIndex: number;
  readonly hasPrev: boolean;
  readonly hasNext: boolean;
  next(): Promise<void>;
  prev(): Promise<void>;
  /** 按当前游标重新加载本页（增删改之后用） */
  reload(): Promise<void>;
  /**
   * 静默刷新本页（轮询用）：不显示加载状态，失败时保留现有数据、不记错误；
   * 正在加载（翻页、筛选）时跳过，免得旧页的结果盖掉新页
   */
  refresh(): Promise<void>;
  /**
   * 清空游标栈回到第一页（筛选条件变化时用）。一开始就定在第一页：
   * 这次加载失败时，reload（「重试」）请求的也是新条件的第一页，而不是旧条件的游标
   */
  reset(): Promise<void>;
}

export interface CursorListOptions {
  /** 创建时立即加载第一页，默认 true */
  immediate?: boolean;
}

interface ListState<T> {
  items: T[];
  loading: boolean;
  error: unknown;
  total: number;
  totalCapped: boolean;
  pageIndex: number;
  hasPrev: boolean;
  hasNext: boolean;
}

type CursorStack = readonly (string | undefined)[];

function createPager<T>(fetcher: CursorFetcher<T>, state: ListState<T>) {
  let cursors: CursorStack = [undefined];
  let nextCursor: string | null = null;
  // 每次加载递增；返回时不是最新一次就丢弃（并发请求只认最后一次）
  let seq = 0;

  function commit(page: CursorPage<T>, index: number, stack: CursorStack): void {
    cursors = stack.slice(0, index + 1);
    nextCursor = page.has_more ? page.next_cursor : null;
    state.items = page.items;
    state.total = page.total;
    state.totalCapped = page.total_capped;
    state.pageIndex = index;
    state.hasPrev = index > 0;
    state.hasNext = nextCursor !== null;
  }

  async function load(index: number, stack: CursorStack, quiet = false): Promise<void> {
    seq += 1;
    const ticket = seq;
    if (!quiet) {
      state.loading = true;
      state.error = undefined;
    }
    try {
      const page = await fetcher(stack[index]);
      if (ticket !== seq) {
        return;
      }
      if (page.items.length === 0 && index > 0) {
        // 本页已被删空（如删掉最后一页的最后一行），退回上一页
        await load(index - 1, stack, quiet);
        return;
      }
      commit(page, index, stack);
    } catch (error) {
      if (ticket === seq && !quiet) {
        state.error = error;
      }
    } finally {
      if (ticket === seq) {
        state.loading = false;
      }
    }
  }

  function reset(): Promise<void> {
    cursors = [undefined];
    nextCursor = null;
    state.pageIndex = 0;
    state.hasPrev = false;
    state.hasNext = false;
    return load(0, cursors);
  }

  return {
    next: (): Promise<void> =>
      nextCursor === null ? Promise.resolve() : load(state.pageIndex + 1, [...cursors, nextCursor]),
    prev: (): Promise<void> =>
      state.pageIndex === 0 ? Promise.resolve() : load(state.pageIndex - 1, cursors),
    reload: (): Promise<void> => load(state.pageIndex, cursors),
    refresh: (): Promise<void> =>
      state.loading ? Promise.resolve() : load(state.pageIndex, cursors, true),
    reset,
  };
}

/**
 * 游标翻页列表：配合 <CursorTable :list="list"> 使用。
 * @example
 * const filters = reactive({ q: '', status: undefined });
 * const list = useCursorList((cursor) => listUsers({ ...filters, cursor }));
 * watch(filters, () => list.reset(), { deep: true });
 */
export function useCursorList<T>(
  fetcher: CursorFetcher<T>,
  options: CursorListOptions = {},
): CursorList<T> {
  const state = shallowReactive<ListState<T>>({
    items: [],
    loading: false,
    error: undefined,
    total: 0,
    totalCapped: false,
    pageIndex: 0,
    hasPrev: false,
    hasNext: false,
  });
  const list = Object.assign(state, createPager(fetcher, state));
  if (options.immediate !== false) {
    void list.reset();
  }
  return list;
}
