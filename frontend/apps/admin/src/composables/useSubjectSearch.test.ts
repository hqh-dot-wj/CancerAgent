import { describe, expect, it, vi } from 'vitest';
import type { DirectorySearchQuery, SubjectOut } from '@/api/directory';
import { DIRECTORY_QUERY_MAX_LENGTH, useSubjectSearch } from './useSubjectSearch';

interface PendingCall {
  query: DirectorySearchQuery;
  signal: AbortSignal;
  resolve(result: SubjectOut[]): void;
  reject(error: unknown): void;
}

/** 每次调用都挂起，由测试决定何时、以什么结果返回 */
function deferredSearcher() {
  const calls: PendingCall[] = [];
  const searcher = vi.fn(
    (query: DirectorySearchQuery, signal: AbortSignal) =>
      new Promise<SubjectOut[]>((resolve, reject) => {
        calls.push({ query, signal, resolve, reject });
      }),
  );
  return { calls, searcher };
}

const alice: SubjectOut = {
  subject_type: 'user',
  subject_id: 'u1',
  name: '爱丽丝',
  detail: 'alice',
};
const bob: SubjectOut = { subject_type: 'user', subject_id: 'u2', name: '鲍勃', detail: 'bob' };

describe('useSubjectSearch', () => {
  it('does not call the server for a blank keyword and clears the results', async () => {
    const { calls, searcher } = deferredSearcher();
    const state = useSubjectSearch(searcher);
    const pending = state.search('ali');
    calls[0]?.resolve([alice]);
    await pending;
    expect(state.found.value).toEqual([alice]);

    await state.search('   ');
    expect(searcher).toHaveBeenCalledTimes(1);
    expect(state.found.value).toEqual([]);
    expect(state.loading.value).toBe(false);
  });

  it('trims the keyword, clips it to the server limit and passes the type', async () => {
    const { calls, searcher } = deferredSearcher();
    const state = useSubjectSearch(searcher);
    const long = `  ${'x'.repeat(DIRECTORY_QUERY_MAX_LENGTH + 1)}  `;
    const pending = state.search(long, 'user');
    expect(state.loading.value).toBe(true);
    calls[0]?.resolve([]);
    await pending;
    expect(calls[0]?.query).toEqual({ q: 'x'.repeat(DIRECTORY_QUERY_MAX_LENGTH), type: 'user' });
    expect(state.loading.value).toBe(false);
  });

  it('keeps only the latest answer and aborts the earlier request', async () => {
    const { calls, searcher } = deferredSearcher();
    const state = useSubjectSearch(searcher);
    const first = state.search('a');
    const second = state.search('b');
    expect(calls[0]?.signal.aborted).toBe(true);

    calls[1]?.resolve([bob]);
    await second;
    calls[0]?.resolve([alice]);
    await first;
    expect(state.found.value).toEqual([bob]);
    expect(state.loading.value).toBe(false);
  });

  it('marks a failed search, ignores a stale failure and recovers on the next search', async () => {
    const { calls, searcher } = deferredSearcher();
    const state = useSubjectSearch(searcher);
    const failing = state.search('a');
    calls[0]?.reject(new Error('forbidden'));
    await failing;
    expect(state.failed.value).toBe(true);
    expect(state.found.value).toEqual([]);

    const stale = state.search('b');
    const latest = state.search('c');
    calls[1]?.reject(new Error('late failure'));
    await stale;
    expect(state.failed.value).toBe(false);
    calls[2]?.resolve([alice]);
    await latest;
    expect(state.failed.value).toBe(false);
    expect(state.found.value).toEqual([alice]);
  });
});
