import type { MetaResponse } from '@agent-platform/api-client';
import { ProblemExtensionsError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { type Component, h, ref } from 'vue';
import { createMemoryHistory, createRouter, type Router, RouterView, useRoute } from 'vue-router';
import { type DraftOut, getAgent, getDraft, saveDraft } from '@/api/agents';
import { confirmed } from '@/components/common/confirm';
import { flush, mount, unmountAll } from '@/testing';
import { SAMPLE_LIMIT_BOUNDS, sampleGraph } from '@/testing/draftEditor';
import type { Graph } from '../dsl/types';
import type { DraftEditor } from './context';
import { useDraftEditor } from './useDraftEditor';

vi.mock('@/api/agents', async (original) => ({
  ...(await original<typeof import('@/api/agents')>()),
  getDraft: vi.fn(),
  saveDraft: vi.fn(),
  getAgent: vi.fn(),
}));

vi.mock('@/components/common/confirm', async (original) => ({
  ...(await original<typeof import('@/components/common/confirm')>()),
  confirmed: vi.fn(),
}));

function draftOf(graph: Graph, revision: number): MetaResponse<DraftOut> {
  const data: DraftOut = {
    graph,
    revision,
    shape: 'simple',
    issues: [],
    has_unpublished_changes: true,
    limit_bounds: SAMPLE_LIMIT_BOUNDS,
  };
  return { data, etag: `"draft-${revision}"` };
}

function problemOf(status: number, code: string): ProblemExtensionsError {
  return new ProblemExtensionsError({ type: 'about:blank', title: code, status, code });
}

let editor: DraftEditor;

/** 详情页的替身：按路由里的 id 建编辑器（同一条路由换 id 时组件复用） */
const Workspace: Component = {
  setup() {
    const route = useRoute();
    editor = useDraftEditor(String(route.params.id), { canView: ref(true), canEdit: ref(true) });
    return () => h('div', { class: 'workspace' });
  },
};

const Blank: Component = { render: () => h('div', { class: 'list' }) };

async function routerAt(path: string): Promise<Router> {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/agents/:id', component: Workspace },
      { path: '/agents', component: Blank },
    ],
  });
  await router.push(path);
  return router;
}

/** 在 <RouterView> 里打开 /agents/a 的编辑器：路由守卫要挂在路由组件之下 */
async function openRoute(): Promise<Router> {
  const router = await routerAt('/agents/a');
  mount(RouterView, {}, {}, { router });
  await flush();
  return router;
}

function edit(): void {
  editor.apply({ type: 'node.config', nodeId: 'agent', path: ['query'], value: 'changed' });
}

beforeEach(() => {
  vi.mocked(getDraft).mockResolvedValue(draftOf(sampleGraph('chat'), 1));
  vi.mocked(saveDraft).mockImplementation(async (_id, graph) => draftOf(graph, 2));
  vi.mocked(confirmed).mockResolvedValue(false);
});

afterEach(() => {
  unmountAll();
  vi.clearAllMocks();
});

describe('leaving the editor', () => {
  it('saves before leaving the route', async () => {
    const router = await openRoute();
    let finish = (): void => undefined;
    vi.mocked(saveDraft).mockImplementationOnce(
      (_id, graph) =>
        new Promise((resolve) => {
          finish = () => resolve(draftOf(graph, 2));
        }),
    );
    edit();
    const leaving = router.push('/agents');
    await vi.waitFor(() => expect(saveDraft).toHaveBeenCalledTimes(1));
    // 保存回来之前不离开
    expect(router.currentRoute.value.path).toBe('/agents/a');
    finish();
    await leaving;
    expect(router.currentRoute.value.path).toBe('/agents');
    expect(confirmed).not.toHaveBeenCalled();
  });

  it('asks before dropping changes that could not be saved', async () => {
    const router = await openRoute();
    vi.mocked(saveDraft).mockRejectedValue(new TypeError('Failed to fetch'));
    edit();
    await router.push('/agents');
    expect(confirmed).toHaveBeenCalledWith(expect.objectContaining({ title: '有未保存的修改' }));
    expect(router.currentRoute.value.path).toBe('/agents/a');

    vi.mocked(confirmed).mockResolvedValue(true);
    await router.push('/agents');
    expect(router.currentRoute.value.path).toBe('/agents');
  });

  it('lets go without prompts when the agent was deleted', async () => {
    const router = await openRoute();
    vi.mocked(saveDraft).mockRejectedValue(problemOf(404, 'AGENT_NOT_FOUND'));
    edit();
    await router.push('/agents');
    expect(router.currentRoute.value.path).toBe('/agents');
    expect(confirmed).not.toHaveBeenCalled();
    expect(getAgent).not.toHaveBeenCalled();
    expect(document.querySelector('.el-message')).toBeNull();
    // 卸载时也不再重试
    expect(saveDraft).toHaveBeenCalledTimes(1);
  });

  it('saves before switching to another agent on the same route', async () => {
    const router = await openRoute();
    edit();
    await router.push('/agents/b');
    expect(saveDraft).toHaveBeenCalledTimes(1);
    expect(vi.mocked(saveDraft).mock.calls[0]?.[0]).toBe('a');
    expect(router.currentRoute.value.path).toBe('/agents/b');
  });

  it('does not save for a query change on the same agent', async () => {
    const router = await openRoute();
    edit();
    await router.push('/agents/a?tab=versions');
    expect(saveDraft).not.toHaveBeenCalled();
  });

  it('sends unsaved changes when the editor is unmounted', async () => {
    mount(Workspace, {}, {}, { router: await routerAt('/agents/a') });
    await flush();
    edit();
    unmountAll();
    await flush();
    expect(saveDraft).toHaveBeenCalled();
  });

  it('saves when the page is hidden', async () => {
    await openRoute();
    edit();
    const state = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    document.dispatchEvent(new Event('visibilitychange'));
    await flush();
    state.mockRestore();
    expect(saveDraft).toHaveBeenCalledTimes(1);
  });

  it('asks the browser to confirm closing with unsaved changes', async () => {
    await openRoute();
    const clean = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(clean);
    expect(clean.defaultPrevented).toBe(false);

    edit();
    const dirty = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(dirty);
    expect(dirty.defaultPrevented).toBe(true);
  });
});
