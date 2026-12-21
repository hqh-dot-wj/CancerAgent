import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter, type Router } from 'vue-router';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import type { EmbeddingSpaceOut } from '@/api/modelHub';
import { useCursorList } from '@/composables/useCursorList';
import { ROUTE_NAMES } from '@/router/routes';
import { findByText, flush, mount, probeTableColumns, unmountAll } from '@/testing';
import KbTable from './KbTable.vue';

const listEmbeddingSpaces = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: async () => [],
  listRoutes: async () => [],
  listEmbeddingSpaces: (...args: unknown[]) => listEmbeddingSpaces(...args),
}));

const Blank = { render: () => null };

function kb(overrides: Partial<KnowledgeBaseOut>): KnowledgeBaseOut {
  return {
    id: 'kb1',
    name: '制度库',
    description: '公司制度与流程',
    status: 'active',
    space_id: 1,
    pending_space_id: null,
    document_count: 12,
    chunk_count: 345,
    updated_at: '2026-12-02T08:00:00Z',
    my_actions: ['view'],
    ...overrides,
  } as KnowledgeBaseOut;
}

function router(): Router {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/knowledge', name: ROUTE_NAMES.knowledgeList, component: Blank },
      { path: '/knowledge/:kbId', name: ROUTE_NAMES.knowledgeDetail, component: Blank },
    ],
  });
}

function listOf(items: KnowledgeBaseOut[]) {
  return useCursorList<KnowledgeBaseOut>(async () => ({
    items,
    next_cursor: null,
    has_more: false,
    total: items.length,
    total_capped: false,
  }));
}

describe('KbTable', () => {
  beforeEach(() => {
    listEmbeddingSpaces.mockResolvedValue([
      { id: 1, name: '通用向量', dims: 1024, vector_type: 'vector' } as EmbeddingSpaceOut,
    ]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('links names to the detail page and renders every column for a row without fields', async () => {
    const list = listOf([
      kb({}),
      kb({ id: 'kb2', name: '产品库', status: 'deleting', pending_space_id: 2 }),
    ]);
    const { root } = mount(
      KbTable,
      { list },
      { permissions: ['model.read'] },
      { router: router() },
    );
    await flush();

    const link = root.querySelector<HTMLAnchorElement>('a.kb-table__name');
    expect(link?.getAttribute('href')).toBe('/knowledge/kb1');
    expect(root.textContent).toContain('公司制度与流程');
    expect(root.textContent).toContain('通用向量');
    expect(root.textContent).toContain('换模型中');
    expect(root.textContent).toContain('删除中');
    expect(root.querySelectorAll('.el-tag')).toHaveLength(2);
    const probe = probeTableColumns();
    expect(probe.failures).toEqual([]);
    expect(probe.probed).toBeGreaterThan(0);
  });

  it('shows the space id without model.read', async () => {
    const { root } = mount(
      KbTable,
      { list: listOf([kb({ space_id: 7 })]) },
      {},
      { router: router() },
    );
    await flush();
    expect(listEmbeddingSpaces).not.toHaveBeenCalled();
    expect(root.textContent).toContain('#7');
  });

  it('offers creation from the empty state only when allowed', async () => {
    const onCreate = vi.fn();
    const mounted = mount(
      KbTable,
      { list: listOf([]), creatable: false, onCreate },
      {},
      { router: router() },
    );
    await flush();
    expect(mounted.root.textContent).toContain('暂无知识库');
    expect(findByText('新建知识库')).toBeUndefined();

    mounted.props.creatable = true;
    await flush();
    findByText('新建知识库')?.click();
    expect(onCreate).toHaveBeenCalledTimes(1);
  });
});
