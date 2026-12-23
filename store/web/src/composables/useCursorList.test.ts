import { flushPromises } from '@vue/test-utils';
import { describe, expect, it, vi } from 'vitest';
import type { CursorPage } from '@/api/types';
import { useCursorList } from './useCursorList';

function page(items: string[], next: string | null, total = 5): CursorPage<string> {
  return { items, next_cursor: next, has_more: next !== null, total };
}

const PAGES: Record<string, CursorPage<string>> = {
  first: page(['a', 'b'], 'c1'),
  c1: page(['c', 'd'], 'c2'),
  c2: page(['e'], null),
};

function makeFetcher() {
  return vi.fn(async (cursor?: string) => PAGES[cursor ?? 'first'] ?? page([], null));
}

describe('useCursorList', () => {
  it('创建时加载第一页；往后翻用后端给的游标，往前翻回到上一页', async () => {
    const list = useCursorList(makeFetcher());
    expect(list.loading).toBe(true);
    await flushPromises();
    expect(list).toMatchObject({ items: ['a', 'b'], total: 5, hasPrev: false, hasNext: true });
    await list.next();
    await list.next();
    expect(list).toMatchObject({ items: ['e'], hasPrev: true, hasNext: false });
    await list.next();
    expect(list.items).toEqual(['e']);
    await list.prev();
    expect(list.items).toEqual(['c', 'd']);
  });

  it('条件变了回到第一页', async () => {
    const fetcher = makeFetcher();
    const list = useCursorList(fetcher);
    await flushPromises();
    await list.next();
    await list.reset();
    expect(fetcher).toHaveBeenLastCalledWith(undefined);
    expect(list).toMatchObject({ items: ['a', 'b'], hasPrev: false });
  });

  it('这一页删空了，退回上一页', async () => {
    const fetcher = makeFetcher();
    const list = useCursorList(fetcher);
    await flushPromises();
    await list.next();
    fetcher.mockResolvedValueOnce(page([], null, 2));
    await list.reload();
    expect(list).toMatchObject({ items: ['a', 'b'], hasPrev: false });
  });

  it('加载失败：记下错误，保留已有的数据；静默刷新失败不提示', async () => {
    const fetcher = makeFetcher();
    const list = useCursorList(fetcher);
    await flushPromises();
    fetcher.mockRejectedValueOnce(new Error('test'));
    await list.refresh();
    expect(list.error).toBeUndefined();
    fetcher.mockRejectedValueOnce(new Error('test'));
    await list.reload();
    expect(list.error).toBeInstanceOf(Error);
    expect(list.items).toEqual(['a', 'b']);
  });
});
