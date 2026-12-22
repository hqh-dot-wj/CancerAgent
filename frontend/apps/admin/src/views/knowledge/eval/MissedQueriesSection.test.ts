import { formatDateTime } from '@agent-platform/shared';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { defineComponent, h, ref } from 'vue';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import {
  deleteMissedQuery,
  listMissedQueries,
  type MissedQueryOut,
  updateMissedQueryStatus,
} from '@/api/knowledgeRetrieval';
import { findByText, flush, mount, probeTableColumns, unmountAll } from '@/testing';
import { provideDiagnoseBridge } from '../tabs';
import MissedQueriesSection from './MissedQueriesSection.vue';

vi.mock('@/api/knowledgeRetrieval', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeRetrieval')>()),
  listMissedQueries: vi.fn(),
  updateMissedQueryStatus: vi.fn(),
  deleteMissedQuery: vi.fn(),
}));

function kb(actions: string[]): KnowledgeBaseOut {
  return { id: 'kb1', name: '财务制度', status: 'active', my_actions: actions } as KnowledgeBaseOut;
}

const EDITOR = kb(['view', 'use', 'edit']);
const VIEWER = kb(['view', 'use']);

function missed(id: string, patch: Partial<MissedQueryOut> = {}): MissedQueryOut {
  return {
    id,
    query_text: '红冲怎么走流程',
    source: 'hit_test',
    status: 'open',
    occurrences: 3,
    hit_count: 0,
    top_score: 0.5481,
    created_at: '2026-12-21T08:00:00Z',
    last_seen_at: '2026-12-21T09:00:00Z',
    ...patch,
  };
}

function page(items: MissedQueryOut[]) {
  return { items, next_cursor: null, has_more: false, total: items.length, total_capped: false };
}

function mountWithBridge(current: KnowledgeBaseOut) {
  const pendingQuery = ref<string | null>(null);
  const diagnose = vi.fn((query: string) => {
    pendingQuery.value = query;
  });
  const Host = defineComponent({
    setup() {
      provideDiagnoseBridge({ pendingQuery, diagnose });
      return () => h(MissedQueriesSection, { kb: current });
    },
  });
  const mounted = mount(Host, {});
  return { ...mounted, diagnose };
}

describe('MissedQueriesSection', () => {
  beforeEach(() => {
    vi.mocked(listMissedQueries)
      .mockReset()
      .mockResolvedValue(page([missed('m1')]));
    vi.mocked(updateMissedQueryStatus)
      .mockReset()
      .mockResolvedValue(missed('m1', { status: 'resolved' }));
    vi.mocked(deleteMissedQuery).mockReset().mockResolvedValue();
  });

  afterEach(unmountAll);

  it('lists open queries by default with count, hits and top score, and survives empty rows', async () => {
    const { root } = mount(MissedQueriesSection, { kb: EDITOR });
    await flush();
    expect(listMissedQueries).toHaveBeenCalledWith('kb1', { status: 'open', cursor: undefined });
    const text = root.textContent ?? '';
    expect(text).toContain('红冲怎么走流程');
    expect(text).toContain('0.548');
    expect(text).toContain('待优化');
    const headers = [...root.querySelectorAll('.el-table__header th')].map((th) =>
      th.textContent?.trim(),
    );
    expect(headers).toEqual(expect.arrayContaining(['来源', '首次出现', '最近出现']));
    expect(text).toContain('命中测试');
    expect(text).toContain(formatDateTime('2026-12-21T08:00:00Z'));
    const probe = probeTableColumns();
    expect(probe.failures).toEqual([]);
    expect(probe.probed).toBeGreaterThan(0);
  });

  it('names where a query came from', async () => {
    vi.mocked(listMissedQueries).mockResolvedValue(page([missed('m2', { source: 'runtime' })]));
    const { root } = mount(MissedQueriesSection, { kb: VIEWER });
    await flush();
    expect(root.querySelector('.el-table__body')?.textContent).toContain('运行时');
  });

  it('lets editors resolve or ignore an open query and reloads', async () => {
    mount(MissedQueriesSection, { kb: EDITOR });
    await flush();
    findByText('标为已解决')?.click();
    await vi.waitFor(() =>
      expect(updateMissedQueryStatus).toHaveBeenCalledWith('kb1', 'm1', 'resolved'),
    );
    findByText('忽略')?.click();
    await vi.waitFor(() =>
      expect(updateMissedQueryStatus).toHaveBeenCalledWith('kb1', 'm1', 'ignored'),
    );
    expect(listMissedQueries).toHaveBeenCalledTimes(3);
  });

  it('asks before deleting with its own message', async () => {
    mount(MissedQueriesSection, { kb: EDITOR });
    await flush();
    findByText('删除')?.click();
    const box = await vi.waitFor(() => {
      const found = document.querySelector('.el-message-box');
      expect(found).not.toBeNull();
      return found as HTMLElement;
    });
    expect(box.textContent).toContain('删除后不能恢复');
    [...box.querySelectorAll<HTMLButtonElement>('.el-message-box__btns button')].at(-1)?.click();
    await vi.waitFor(() => expect(deleteMissedQuery).toHaveBeenCalledWith('kb1', 'm1'));
  });

  it('shows viewers the list without status changes or delete', async () => {
    vi.mocked(listMissedQueries).mockResolvedValue(page([missed('m1'), missed('m2')]));
    mount(MissedQueriesSection, { kb: VIEWER });
    await flush();
    expect(document.body.textContent).toContain('红冲怎么走流程');
    expect(findByText('标为已解决')).toBeUndefined();
    expect(findByText('忽略')).toBeUndefined();
    expect(findByText('删除')).toBeUndefined();
  });

  it('jumps to reverse diagnosis only when the detail page provides the bridge', async () => {
    mount(MissedQueriesSection, { kb: VIEWER });
    await flush();
    expect(findByText('逆向诊断')).toBeUndefined();
    unmountAll();

    const { diagnose } = mountWithBridge(VIEWER);
    await flush();
    findByText('逆向诊断')?.click();
    expect(diagnose).toHaveBeenCalledWith('红冲怎么走流程');
  });
});
