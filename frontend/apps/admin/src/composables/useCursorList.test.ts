import { describe, expect, it, vi } from 'vitest';
import { effect } from 'vue';
import { type CursorPage, useCursorList } from './useCursorList';

/** 后端替身：按 cursor（即起始下标）切片，每页 2 条 */
function fakeBackend(rows: string[], pageSize = 2) {
  const data = { rows };
  const fetcher = vi.fn(async (cursor?: string): Promise<CursorPage<string>> => {
    const start = cursor ? Number(cursor) : 0;
    const end = start + pageSize;
    const hasMore = end < data.rows.length;
    return {
      items: data.rows.slice(start, end),
      next_cursor: hasMore ? String(end) : null,
      has_more: hasMore,
      total: data.rows.length,
      total_capped: false,
    };
  });
  return { data, fetcher };
}

function deferredPage() {
  let resolve!: (page: CursorPage<string>) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<CursorPage<string>>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function page(items: string[], extra: Partial<CursorPage<string>> = {}): CursorPage<string> {
  return {
    items,
    next_cursor: null,
    has_more: false,
    total: items.length,
    total_capped: false,
    ...extra,
  };
}

async function settle(): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, 0));
}

describe('useCursorList', () => {
  it('loads the first page immediately', async () => {
    const { fetcher } = fakeBackend(['a', 'b', 'c', 'd', 'e']);
    const list = useCursorList(fetcher);
    expect(list.loading).toBe(true);
    await settle();

    expect(fetcher).toHaveBeenCalledWith(undefined);
    expect(list.items).toEqual(['a', 'b']);
    expect(list.total).toBe(5);
    expect(list.loading).toBe(false);
    expect(list.pageIndex).toBe(0);
    expect(list.hasPrev).toBe(false);
    expect(list.hasNext).toBe(true);
  });

  it('can wait for an explicit reset', async () => {
    const { fetcher } = fakeBackend(['a']);
    const list = useCursorList(fetcher, { immediate: false });
    await settle();
    expect(fetcher).not.toHaveBeenCalled();

    await list.reset();
    expect(list.items).toEqual(['a']);
  });

  it('pages forward and back with the cursor stack', async () => {
    const { fetcher } = fakeBackend(['a', 'b', 'c', 'd', 'e']);
    const list = useCursorList(fetcher, { immediate: false });
    await list.reset();

    await list.next();
    expect(list.items).toEqual(['c', 'd']);
    expect(list.pageIndex).toBe(1);
    expect(list.hasPrev).toBe(true);

    await list.next();
    expect(list.items).toEqual(['e']);
    expect(list.hasNext).toBe(false);

    await list.next();
    expect(fetcher).toHaveBeenCalledTimes(3);

    await list.prev();
    expect(list.items).toEqual(['c', 'd']);
    expect(fetcher).toHaveBeenLastCalledWith('2');

    await list.prev();
    expect(list.items).toEqual(['a', 'b']);
    expect(list.hasPrev).toBe(false);
    expect(fetcher).toHaveBeenLastCalledWith(undefined);

    await list.prev();
    expect(fetcher).toHaveBeenCalledTimes(5);
  });

  it('reload keeps the current page and reset goes back to the first', async () => {
    const { data, fetcher } = fakeBackend(['a', 'b', 'c', 'd']);
    const list = useCursorList(fetcher, { immediate: false });
    await list.reset();
    await list.next();

    data.rows = ['a', 'b', 'x', 'd'];
    await list.reload();
    expect(list.items).toEqual(['x', 'd']);
    expect(fetcher).toHaveBeenLastCalledWith('2');

    await list.reset();
    expect(list.items).toEqual(['a', 'b']);
    expect(list.pageIndex).toBe(0);
  });

  it('refreshes the current page quietly, keeping data on failure', async () => {
    const { data, fetcher } = fakeBackend(['a', 'b', 'c', 'd']);
    const list = useCursorList(fetcher, { immediate: false });
    await list.reset();
    await list.next();

    const seen: boolean[] = [];
    effect(() => seen.push(list.loading));
    data.rows = ['a', 'b', 'x', 'd'];
    await list.refresh();
    expect(list.items).toEqual(['x', 'd']);
    expect(seen).toEqual([false]);

    fetcher.mockRejectedValueOnce(new Error('boom'));
    await list.refresh();
    expect(list.items).toEqual(['x', 'd']);
    expect(list.error).toBeUndefined();
  });

  it('skips a refresh while a page is loading, so the new page wins', async () => {
    const { fetcher } = fakeBackend(['a', 'b', 'c']);
    const list = useCursorList(fetcher, { immediate: false });
    await list.reset();
    const pending = deferredPage();
    fetcher.mockReturnValueOnce(pending.promise);
    const turning = list.next();

    await list.refresh();
    pending.resolve(page(['c']));
    await turning;
    expect(list.items).toEqual(['c']);
    expect(list.pageIndex).toBe(1);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it('steps back when the current page becomes empty', async () => {
    const { data, fetcher } = fakeBackend(['a', 'b', 'c']);
    const list = useCursorList(fetcher, { immediate: false });
    await list.reset();
    await list.next();
    expect(list.items).toEqual(['c']);

    data.rows = ['a', 'b'];
    await list.reload();
    expect(list.items).toEqual(['a', 'b']);
    expect(list.pageIndex).toBe(0);
    expect(list.hasNext).toBe(false);
    expect(list.loading).toBe(false);
  });

  it('only accepts the latest response', async () => {
    const first = deferredPage();
    const second = deferredPage();
    const fetcher = vi.fn().mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    const list = useCursorList<string>(fetcher, { immediate: false });

    const a = list.reset();
    const b = list.reset();
    second.resolve(page(['new']));
    await b;
    expect(list.items).toEqual(['new']);

    first.resolve(page(['stale']));
    await a;
    expect(list.items).toEqual(['new']);
    expect(list.loading).toBe(false);
  });

  it('ignores errors from superseded requests', async () => {
    const first = deferredPage();
    const fetcher = vi
      .fn()
      .mockReturnValueOnce(first.promise)
      .mockResolvedValueOnce(page(['ok']));
    const list = useCursorList<string>(fetcher, { immediate: false });

    const a = list.reset();
    await list.reset();
    first.reject(new Error('late failure'));
    await a;

    expect(list.error).toBeUndefined();
    expect(list.items).toEqual(['ok']);
  });

  it('keeps the previous page and exposes the error when loading fails', async () => {
    const { fetcher } = fakeBackend(['a', 'b', 'c']);
    const list = useCursorList(fetcher, { immediate: false });
    await list.reset();

    const failure = new Error('boom');
    fetcher.mockRejectedValueOnce(failure);
    await list.next();
    expect(list.error).toBe(failure);
    expect(list.items).toEqual(['a', 'b']);
    expect(list.pageIndex).toBe(0);
    expect(list.loading).toBe(false);

    await list.next();
    expect(list.error).toBeUndefined();
    expect(list.items).toEqual(['c']);
  });

  it('retries the first page of the new filter after a failed reset', async () => {
    const filter = { value: 'all' };
    const fetcher = vi.fn(async (cursor?: string) =>
      page([`${filter.value}-${cursor ?? 'p1'}`], { has_more: true, next_cursor: 'p2' }),
    );
    const list = useCursorList<string>(fetcher, { immediate: false });
    await list.reset();
    await list.next();
    expect(list.items).toEqual(['all-p2']);

    filter.value = 'keyword';
    const failure = new Error('network');
    fetcher.mockRejectedValueOnce(failure);
    await list.reset();
    expect(list.error).toBe(failure);
    expect(list.pageIndex).toBe(0);
    expect(list.hasPrev).toBe(false);
    expect(list.hasNext).toBe(false);

    // CursorTable 的「重试」
    await list.reload();
    expect(fetcher).toHaveBeenLastCalledWith(undefined);
    expect(list.items).toEqual(['keyword-p1']);
    expect(list.pageIndex).toBe(0);
    expect(list.error).toBeUndefined();
  });

  it('reloads the visible page after a failed next', async () => {
    const { fetcher } = fakeBackend(['a', 'b', 'c']);
    const list = useCursorList(fetcher, { immediate: false });
    await list.reset();
    fetcher.mockRejectedValueOnce(new Error('boom'));
    await list.next();

    await list.reload();
    expect(fetcher).toHaveBeenLastCalledWith(undefined);
    expect(list.items).toEqual(['a', 'b']);
    expect(list.hasNext).toBe(true);
  });

  it('reports a capped total', async () => {
    const fetcher = vi.fn(async () =>
      page(['a'], { total: 10000, total_capped: true, has_more: true, next_cursor: 'n' }),
    );
    const list = useCursorList<string>(fetcher, { immediate: false });
    await list.reset();
    expect(list.total).toBe(10000);
    expect(list.totalCapped).toBe(true);
    expect(list.hasNext).toBe(true);
  });

  it('treats has_more without a cursor as the last page', async () => {
    const fetcher = vi.fn(async () => page(['a'], { has_more: true, next_cursor: null }));
    const list = useCursorList<string>(fetcher, { immediate: false });
    await list.reset();
    expect(list.hasNext).toBe(false);
  });

  it('is reactive', async () => {
    const { fetcher } = fakeBackend(['a', 'b', 'c']);
    const list = useCursorList(fetcher, { immediate: false });
    const seen: string[][] = [];
    effect(() => {
      seen.push([...list.items]);
    });

    await list.reset();
    await list.next();
    expect(seen).toEqual([[], ['a', 'b'], ['c']]);
  });
});
