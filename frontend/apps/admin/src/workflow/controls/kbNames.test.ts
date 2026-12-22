import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { nextTick, ref } from 'vue';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import { flush } from '@/testing';
import {
  kbNameOf,
  rememberKnowledgeBases,
  requestKbNames,
  resetKbNames,
  useKbNames,
} from './kbNames';

const getKnowledgeBase = vi.fn();

vi.mock('@/api/knowledge', async (original) => ({
  ...(await original<typeof import('@/api/knowledge')>()),
  getKnowledgeBase: (...args: unknown[]) => getKnowledgeBase(...args),
}));

function kb(id: string, name: string): KnowledgeBaseOut {
  return { id, name } as unknown as KnowledgeBaseOut;
}

function notFound(): ProblemDetailError {
  return new ProblemDetailError({ type: 'about:blank', title: 'Not Found', status: 404 });
}

describe('kbNames', () => {
  afterEach(() => {
    resetKbNames();
    vi.clearAllMocks();
  });

  it('merges the ids asked in one tick and fetches each once', async () => {
    getKnowledgeBase.mockImplementation((id: string) => Promise.resolve(kb(id, `名${id}`)));
    requestKbNames(['kb-1', 'kb-2']);
    requestKbNames(['kb-2', null, 'kb-3']);
    expect(kbNameOf('kb-1')).toBe('kb-1');
    await flush();
    expect(getKnowledgeBase.mock.calls.map(([id]) => id)).toEqual(['kb-1', 'kb-2', 'kb-3']);
    expect(['kb-1', 'kb-2', 'kb-3'].map(kbNameOf)).toEqual(['名kb-1', '名kb-2', '名kb-3']);
    requestKbNames(['kb-1']);
    await flush();
    expect(getKnowledgeBase).toHaveBeenCalledTimes(3);
  });

  it('remembers refusals but retries after network failures', async () => {
    getKnowledgeBase
      .mockRejectedValueOnce(notFound())
      .mockRejectedValueOnce(new TypeError('offline'));
    requestKbNames(['gone', 'flaky']);
    await flush();
    expect([kbNameOf('gone'), kbNameOf('flaky')]).toEqual(['gone', 'flaky']);
    getKnowledgeBase.mockResolvedValue(kb('flaky', '制度'));
    requestKbNames(['gone', 'flaky']);
    await flush();
    expect(getKnowledgeBase.mock.calls.map(([id]) => id)).toEqual(['gone', 'flaky', 'flaky']);
    expect(kbNameOf('flaky')).toBe('制度');
  });

  it('uses bases seen elsewhere without fetching', async () => {
    rememberKnowledgeBases([kb('kb-1', '制度')]);
    requestKbNames(['kb-1']);
    await flush();
    expect(getKnowledgeBase).not.toHaveBeenCalled();
    expect(kbNameOf('kb-1')).toBe('制度');
  });

  it('follows the ids it is given', async () => {
    getKnowledgeBase.mockImplementation((id: string) => Promise.resolve(kb(id, `名${id}`)));
    const ids = ref(['kb-1']);
    const { nameOf } = useKbNames(ids);
    await flush();
    ids.value = ['kb-1', 'kb-2'];
    await nextTick();
    await flush();
    expect(ids.value.map(nameOf)).toEqual(['名kb-1', '名kb-2']);
    expect(getKnowledgeBase).toHaveBeenCalledTimes(2);
  });
});
