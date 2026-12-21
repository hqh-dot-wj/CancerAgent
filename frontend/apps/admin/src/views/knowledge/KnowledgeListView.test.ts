import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter, type Router } from 'vue-router';
import { createKnowledgeBase, type KnowledgeBaseOut, listKnowledgeBases } from '@/api/knowledge';
import type { EmbeddingSpaceOut } from '@/api/modelHub';
import { ROUTE_NAMES } from '@/router/routes';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import KnowledgeListView from './KnowledgeListView.vue';

vi.mock('@/api/knowledge', async (original) => ({
  ...(await original<typeof import('@/api/knowledge')>()),
  listKnowledgeBases: vi.fn(),
  createKnowledgeBase: vi.fn(),
}));

const listEmbeddingSpaces = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: async () => [],
  listRoutes: async () => [],
  listEmbeddingSpaces: (...args: unknown[]) => listEmbeddingSpaces(...args),
}));

const Blank = { render: () => null };
const CREATOR = ['knowledge.create', 'model.read'];

function page(items: KnowledgeBaseOut[]) {
  return { items, next_cursor: null, has_more: false, total: items.length, total_capped: false };
}

async function knowledgeRouter(): Promise<Router> {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/knowledge', name: ROUTE_NAMES.knowledgeList, component: Blank },
      { path: '/knowledge/:kbId', name: ROUTE_NAMES.knowledgeDetail, component: Blank },
    ],
  });
  await router.push('/knowledge');
  return router;
}

async function open(permissions: string[]) {
  const router = await knowledgeRouter();
  const mounted = mount(KnowledgeListView, {}, { permissions }, { router });
  await flush();
  return { ...mounted, router };
}

/** 页头的「新建知识库」（空态里也有一个同名按钮） */
function headerCreate(root: HTMLElement): HTMLElement | undefined {
  return findByText('新建知识库', 'button', root.querySelector('.page-header') ?? root);
}

describe('KnowledgeListView', () => {
  beforeEach(() => {
    vi.mocked(listKnowledgeBases).mockResolvedValue(page([]));
    listEmbeddingSpaces.mockResolvedValue([
      { id: 3, name: '通用向量', dims: 1024, vector_type: 'vector' } as EmbeddingSpaceOut,
    ]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('offers creation only with knowledge.create and model.read', async () => {
    const both = await open(CREATOR);
    expect(headerCreate(both.root)).toBeDefined();
    expect(both.root.querySelectorAll('button')).toHaveLength(2);
    unmountAll();

    for (const permissions of [['knowledge.create'], ['model.read'], []]) {
      const { root } = await open(permissions);
      expect(root.textContent).toContain('暂无知识库');
      expect(findByText('新建知识库')).toBeUndefined();
      unmountAll();
    }
  });

  it('creates a knowledge base and opens it', async () => {
    vi.mocked(createKnowledgeBase).mockResolvedValue({
      id: 'kb-new',
      name: '制度库',
    } as KnowledgeBaseOut);
    const { root, router } = await open(CREATOR);
    headerCreate(root)?.click();
    await flush();

    typeInto(
      document.querySelector<HTMLInputElement>('[name="name"]') as HTMLInputElement,
      '制度库',
    );
    document
      .querySelector('[aria-label="向量空间"]')
      ?.closest<HTMLElement>('.el-select__wrapper')
      ?.click();
    await flush();
    findByText('通用向量 · 1024 · vector', '.el-select-dropdown__item')?.click();
    await flush();
    findByText('新建知识库', '.el-dialog button')?.click();

    await vi.waitFor(() =>
      expect(router.currentRoute.value.name).toBe(ROUTE_NAMES.knowledgeDetail),
    );
    expect(router.currentRoute.value.params.kbId).toBe('kb-new');
    expect(vi.mocked(createKnowledgeBase).mock.calls[0]?.[0]).toMatchObject({
      name: '制度库',
      space_id: 3,
    });
  });

  it('searches by name from the first page', async () => {
    const { root } = await open([]);
    expect(listKnowledgeBases).toHaveBeenLastCalledWith({ q: undefined, cursor: undefined });

    const input = root.querySelector<HTMLInputElement>(
      'input[aria-label="名称"]',
    ) as HTMLInputElement;
    typeInto(input, ' 制度 ');
    input.dispatchEvent(new Event('change'));
    await flush();
    expect(listKnowledgeBases).toHaveBeenLastCalledWith({ q: '制度', cursor: undefined });
  });
});
