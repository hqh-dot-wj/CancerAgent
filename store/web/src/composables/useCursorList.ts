import { shallowReactive } from 'vue';
import type { CursorPage } from '@/api/types';

/** 取一页：cursor 为 undefined 时是第一页，筛选条件由调用方的闭包带进来 */
export type CursorFetcher<T> = (cursor?: string) => Promise<CursorPage<T>>;

/** 游标列表的状态（不要解构，直接用 list.items、list.loading） */
export interface CursorList<T> {
  readonly items: T[];
  readonly loading: boolean;
  /** 最近一次加载的错误；成功或者重新加载时清空 */
  readonly error: unknown;
  readonly total: number;
  readonly hasPrev: boolean;
  readonly hasNext: boolean;
  next(): Promise<void>;
  prev(): Promise<void>;
  /** 重新加载这一页（增删改之后用） */
  reload(): Promise<void>;
  /** 静默刷新这一页（轮询用）：不显示加载状态，失败时保留现有的数据；正在翻页时跳过 */
  refresh(): Promise<void>;
  /** 回到第一页（筛选条件变了时用） */
  reset(): Promise<void>;
}

interface ListState<T> {
  items: T[];
  loading: boolean;
  error: unknown;
  total: number;
  hasPrev: boolean;
  hasNext: boolean;
}

type CursorStack = readonly (string | undefined)[];

/** 后端只给下一页的游标，上一页靠栈：依次是第一页到当前页的游标 */
function createPager<T>(fetcher: CursorFetcher<T>, state: ListState<T>) {
  let stack: CursorStack = [undefined];
  let nextCursor: string | null = null;
  // 每次加载加一；回来时已经不是最新的一次，就丢掉
  let latest = 0;

  function commit(page: CursorPage<T>, cursors: CursorStack): void {
    stack = cursors;
    nextCursor = page.has_more ? (page.next_cursor ?? null) : null;
    state.items = page.items;
    state.total = page.total;
    state.hasPrev = stack.length > 1;
    state.hasNext = nextCursor !== null;
  }

  async function load(cursors: CursorStack, quiet = false): Promise<void> {
    latest += 1;
    const ticket = latest;
    if (!quiet) {
      state.loading = true;
      state.error = undefined;
    }
    try {
      const page = await fetcher(cursors.at(-1));
      if (ticket !== latest) {
        return;
      }
      if (page.items.length === 0 && cursors.length > 1) {
        // 这一页被删空了，退回上一页
        await load(cursors.slice(0, -1), quiet);
        return;
      }
      commit(page, cursors);
    } catch (error) {
      if (ticket === latest && !quiet) {
        state.error = error;
      }
    } finally {
      if (ticket === latest) {
        state.loading = false;
      }
    }
  }

  function reset(): Promise<void> {
    // 先定在第一页：这次失败后点「重试」，取的也是新条件的第一页
    stack = [undefined];
    nextCursor = null;
    state.hasPrev = false;
    state.hasNext = false;
    return load(stack);
  }

  return {
    next: () => (nextCursor === null ? Promise.resolve() : load([...stack, nextCursor])),
    prev: () => (stack.length === 1 ? Promise.resolve() : load(stack.slice(0, -1))),
    reload: () => load(stack),
    refresh: () => (state.loading ? Promise.resolve() : load(stack, true)),
    reset,
  };
}

/**
 * 游标翻页的列表，配合 <CursorTable :list="list"> 用；创建时就加载第一页。
 * @example
 * const list = useCursorList((cursor) => listPackages({ ...filters, cursor }));
 * watch(filters, () => list.reset());
 */
export function useCursorList<T>(fetcher: CursorFetcher<T>): CursorList<T> {
  const state = shallowReactive<ListState<T>>({
    items: [],
    loading: false,
    error: undefined,
    total: 0,
    hasPrev: false,
    hasNext: false,
  });
  const list = Object.assign(state, createPager(fetcher, state));
  void list.reset();
  return list;
}
