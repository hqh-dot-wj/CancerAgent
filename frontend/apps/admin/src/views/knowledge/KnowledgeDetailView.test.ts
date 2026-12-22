import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter, type Router } from 'vue-router';
import {
  deleteKnowledgeBase,
  getKbUsage,
  getKnowledgeBase,
  type KbUsageOut,
  type KnowledgeBaseOut,
} from '@/api/knowledge';
import { ROUTE_NAMES } from '@/router/routes';
import { findByText, flush, mount, unmountAll } from '@/testing';
import KnowledgeDetailView from './KnowledgeDetailView.vue';

/** 各页签由别的组实现：换成只显示名字、能抛 changed 的桩 */
const { tabStub } = vi.hoisted(() => ({
  tabStub: async (name: string) => {
    const { defineComponent, h } = await import('vue');
    return {
      default: defineComponent({
        name: `Stub-${name}`,
        emits: ['changed'],
        setup(_props, { emit }) {
          return () =>
            h('div', { class: 'tab-stub', 'data-tab': name }, [
              h('button', { onClick: () => emit('changed') }, `changed-${name}`),
            ]);
        },
      }),
    };
  },
}));

vi.mock('./documents/DocumentsTab.vue', () => tabStub('documents'));
vi.mock('./retrieval/HitTestTab.vue', () => tabStub('hit-test'));
vi.mock('./eval/EvalTab.vue', () => tabStub('eval'));
vi.mock('./terms/TermsTab.vue', () => tabStub('terms'));
vi.mock('./settings/SettingsTab.vue', () => tabStub('settings'));
vi.mock('./spaces/SpacesTab.vue', () => tabStub('spaces'));
vi.mock('@/components/grant/ResourceGrantPanel.vue', () => tabStub('grants'));

vi.mock('@/api/knowledge', async (original) => ({
  ...(await original<typeof import('@/api/knowledge')>()),
  getKnowledgeBase: vi.fn(),
  deleteKnowledgeBase: vi.fn(),
  getKbUsage: vi.fn(),
}));

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: async () => [],
  listRoutes: async () => [],
  listEmbeddingSpaces: async () => [{ id: 1, name: '通用向量', dims: 1024, vector_type: 'vector' }],
}));

const Blank = { render: () => null };
const OWNER = ['view', 'use', 'edit', 'grant', 'transfer', 'delete'];
const ALL_TABS = ['文档', '命中测试', '评测', '术语', '设置', '换模型', '授权'];

function kb(actions: string[], overrides: Partial<KnowledgeBaseOut> = {}): KnowledgeBaseOut {
  return {
    id: 'kb1',
    name: '制度库',
    status: 'active',
    space_id: 1,
    document_count: 12,
    paragraph_count: 40,
    chunk_count: 345,
    question_count: 6,
    storage_bytes: 4096,
    failed_count: 0,
    processing_count: 0,
    my_actions: actions,
    ...overrides,
  } as KnowledgeBaseOut;
}

async function open(path: string, permissions: string[] = ['model.read']) {
  const router: Router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/knowledge', name: ROUTE_NAMES.knowledgeList, component: Blank },
      { path: '/knowledge/:kbId', name: ROUTE_NAMES.knowledgeDetail, component: Blank },
    ],
  });
  await router.push(path);
  const mounted = mount(KnowledgeDetailView, {}, { permissions }, { router });
  await flush();
  await flush();
  return { ...mounted, router };
}

function tabNames(root: HTMLElement): string[] {
  return [...root.querySelectorAll('.el-tabs__item')].map((tab) => tab.textContent?.trim() ?? '');
}

function activeTab(root: HTMLElement): string {
  return root.querySelector('.el-tabs__item.is-active')?.textContent?.trim() ?? '';
}

function mountedStubs(root: HTMLElement): string[] {
  return [...root.querySelectorAll<HTMLElement>('.tab-stub')].map((el) => el.dataset.tab ?? '');
}

describe('KnowledgeDetailView', () => {
  beforeEach(() => {
    vi.mocked(getKnowledgeBase).mockResolvedValue(kb(OWNER));
    vi.mocked(getKbUsage).mockResolvedValue({
      cost_cny: 1.5,
      by_purpose: [],
    } as unknown as KbUsageOut);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('shows the not-found page on 404', async () => {
    vi.mocked(getKnowledgeBase).mockRejectedValue(
      new ProblemDetailError({ type: 'about:blank', title: '资源不存在', status: 404 }),
    );
    const { root } = await open('/knowledge/kb-x');
    expect(getKnowledgeBase).toHaveBeenCalledWith('kb-x', expect.any(AbortSignal));
    expect(root.textContent).toContain('知识库不存在或无权访问');
    expect(root.querySelector('.el-tabs')).toBeNull();
  });

  it('gives the owner every tab, the readings and the delete button', async () => {
    const { root } = await open('/knowledge/kb1');
    expect(root.querySelector('h1')?.textContent).toBe('制度库');
    expect(root.textContent).toContain('文档12');
    expect(root.textContent).toContain('段落40');
    expect(root.textContent).toContain('分块345');
    expect(root.textContent).toContain('关联问题6');
    expect(root.textContent).toContain('存储4 KB');
    expect(root.textContent).toContain('近 30 天花费1.5 元');
    expect(tabNames(root)).toEqual(ALL_TABS);
    expect(findByText('删除')).toBeDefined();
  });

  it('hides settings, access and delete from viewers', async () => {
    vi.mocked(getKnowledgeBase).mockResolvedValue(kb(['view', 'use']));
    const { root } = await open('/knowledge/kb1');
    expect(tabNames(root)).toEqual(['文档', '命中测试', '评测', '术语', '换模型']);
    expect(findByText('删除')).toBeUndefined();
  });

  it('leaves manage_any admins only the access tab and delete', async () => {
    vi.mocked(getKnowledgeBase).mockResolvedValue(kb(['grant', 'transfer', 'delete']));
    const { root } = await open('/knowledge/kb1');
    expect(tabNames(root)).toEqual(['授权']);
    expect(mountedStubs(root)).toEqual(['grants']);
    expect(findByText('删除')).toBeDefined();
  });

  it('is read-only while deleting, the access tab included', async () => {
    vi.mocked(getKnowledgeBase).mockResolvedValue(kb(OWNER, { status: 'deleting' }));
    const { root } = await open('/knowledge/kb1?tab=grants');
    expect(root.textContent).toContain('删除中');
    expect(findByText('删除')).toBeUndefined();
    expect(root.querySelector('[data-tab="grants"]')?.hasAttribute('readonly')).toBe(true);
  });

  it('switches to the documents tab when the failed documents are clicked', async () => {
    vi.mocked(getKnowledgeBase).mockResolvedValue(kb(OWNER, { failed_count: 3 }));
    const { root, router } = await open('/knowledge/kb1?tab=terms');
    findByText('失败 3')?.click();
    await vi.waitFor(() => expect(router.currentRoute.value.query.tab).toBe('documents'));
    await flush();
    expect(activeTab(root)).toBe('文档');
  });

  it('opens the tab named by ?tab= and mounts tabs lazily, keeping them', async () => {
    const { root, router } = await open('/knowledge/kb1?tab=terms');
    expect(activeTab(root)).toBe('术语');
    expect(mountedStubs(root)).toEqual(['terms']);

    root.querySelector<HTMLElement>('#tab-settings')?.click();
    await vi.waitFor(() => expect(router.currentRoute.value.query.tab).toBe('settings'));
    await flush();
    expect(activeTab(root)).toBe('设置');
    expect(mountedStubs(root)).toEqual(['terms', 'settings']);

    await router.replace({ query: { tab: 'eval' } });
    await flush();
    expect(activeTab(root)).toBe('评测');
  });

  it('replaces a ?tab= the viewer cannot see with the one shown', async () => {
    vi.mocked(getKnowledgeBase).mockResolvedValue(kb(['view']));
    const { root, router } = await open('/knowledge/kb1?tab=settings');
    expect(activeTab(root)).toBe('文档');
    await vi.waitFor(() => expect(router.currentRoute.value.query.tab).toBe('documents'));
  });

  it('reloads the knowledge base when a tab changes it', async () => {
    vi.mocked(getKnowledgeBase)
      .mockResolvedValueOnce(kb(OWNER))
      .mockResolvedValueOnce(kb(OWNER, { document_count: 13 }));
    const { root } = await open('/knowledge/kb1');
    findByText('changed-documents')?.click();
    await vi.waitFor(() => expect(root.textContent).toContain('文档13'));
    expect(getKnowledgeBase).toHaveBeenCalledTimes(2);
  });

  it('goes back to the list after deleting', async () => {
    vi.mocked(deleteKnowledgeBase).mockResolvedValue();
    const { router } = await open('/knowledge/kb1');
    findByText('删除')?.click();
    const box = await vi.waitFor(() => {
      const found = document.querySelector('.el-message-box');
      expect(found).not.toBeNull();
      return found as HTMLElement;
    });
    expect(box.textContent).toContain('删除「制度库」后，文档、分块和向量都会清除，不能恢复。');
    [...box.querySelectorAll<HTMLButtonElement>('.el-message-box__btns button')].at(-1)?.click();

    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe(ROUTE_NAMES.knowledgeList));
    expect(deleteKnowledgeBase).toHaveBeenCalledWith('kb1');
    expect(router.currentRoute.value.query.tab).toBeUndefined();
  });
});
