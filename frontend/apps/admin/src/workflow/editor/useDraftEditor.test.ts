import type { MetaResponse } from '@agent-platform/api-client';
import { ProblemExtensionsError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { type Component, h, ref } from 'vue';
import { type DraftOut, getDraft, saveDraft } from '@/api/agents';
import { mount, unmountAll } from '@/testing';
import { SAMPLE_LIMIT_BOUNDS, sampleGraph } from '@/testing/draftEditor';
import { findNode, type GraphOp } from '../dsl/graph';
import type { Graph, Issue } from '../dsl/types';
import { SAVE_DELAY_MS, SAVE_MAX_WAIT_MS } from './autosave';
import type { DraftEditor } from './context';
import { issueKey } from './issues';
import { useDraftEditor } from './useDraftEditor';

vi.mock('@/api/agents', async (original) => ({
  ...(await original<typeof import('@/api/agents')>()),
  getDraft: vi.fn(),
  saveDraft: vi.fn(),
  getAgent: vi.fn(),
}));

const AGENT_ID = 'agent-1';

function draftOf(graph: Graph, revision: number, extra: Partial<DraftOut> = {}) {
  const data: DraftOut = {
    graph,
    revision,
    shape: 'simple',
    issues: [],
    has_unpublished_changes: true,
    limit_bounds: SAMPLE_LIMIT_BOUNDS,
    ...extra,
  };
  return { data, etag: `"draft-${revision}"` } satisfies MetaResponse<DraftOut>;
}

function problemOf(status: number, code: string, extensions: Record<string, unknown> = {}) {
  return new ProblemExtensionsError({ type: 'about:blank', title: code, status, code }, extensions);
}

/** 改智能体节点的用户消息 */
function setQuery(value: string): GraphOp {
  return { type: 'node.config', nodeId: 'agent', path: ['query'], value };
}

function queryOf(graph: Graph | null | undefined): unknown {
  return (findNode(graph, 'agent')?.config as { query?: unknown } | undefined)?.query;
}

/** 保存时回显请求里的图，revision 递增 */
function echoSaves(): void {
  let revision = 1;
  vi.mocked(saveDraft).mockImplementation(async (_id, graph) => {
    revision += 1;
    return draftOf(graph, revision);
  });
}

const canView = ref(true);
const canEdit = ref(true);
let editor: DraftEditor;

const Host: Component = {
  setup() {
    editor = useDraftEditor(AGENT_ID, { canView, canEdit });
    return () => h('div');
  },
};

async function settle(): Promise<void> {
  await vi.advanceTimersByTimeAsync(0);
}

async function open(): Promise<DraftEditor> {
  mount(Host, {});
  await settle();
  return editor;
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.mocked(getDraft).mockResolvedValue(draftOf(sampleGraph('chat'), 1));
  echoSaves();
});

afterEach(() => {
  unmountAll();
  vi.useRealTimers();
  vi.clearAllMocks();
  canView.value = true;
  canEdit.value = true;
});

describe('useDraftEditor: loading', () => {
  it('loads the draft with its ETag', async () => {
    const draft = await open();
    expect(getDraft).toHaveBeenCalledWith(AGENT_ID, expect.any(AbortSignal));
    expect(draft.graph.value).toEqual(sampleGraph('chat'));
    expect(draft.meta.value).toMatchObject({ revision: 1, etag: '"draft-1"', shape: 'simple' });
    expect(draft.loading.value).toBe(false);
    expect(draft.dirty.value).toBe(false);
    expect(draft.saveStatus.value).toBe('idle');
  });

  it('waits for view permission', async () => {
    canView.value = false;
    const draft = await open();
    expect(getDraft).not.toHaveBeenCalled();
    canView.value = true;
    await settle();
    expect(getDraft).toHaveBeenCalledTimes(1);
    expect(draft.graph.value).not.toBeNull();
  });
});

describe('useDraftEditor: autosave', () => {
  it('saves 1.5 seconds after the last change', async () => {
    const draft = await open();
    draft.apply(setQuery('a'));
    expect(draft.dirty.value).toBe(true);
    expect(draft.saveStatus.value).toBe('saving');
    await vi.advanceTimersByTimeAsync(SAVE_DELAY_MS - 1);
    draft.apply(setQuery('ab'));
    await vi.advanceTimersByTimeAsync(SAVE_DELAY_MS - 1);
    expect(saveDraft).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(saveDraft).toHaveBeenCalledTimes(1);
    expect(saveDraft).toHaveBeenCalledWith(AGENT_ID, draft.graph.value, '"draft-1"');
    expect(draft.dirty.value).toBe(false);
    expect(draft.saveStatus.value).toBe('saved');
    expect(draft.meta.value).toMatchObject({ revision: 2, etag: '"draft-2"' });
  });

  it('saves at least every 10 seconds while changes keep coming', async () => {
    const draft = await open();
    const step = SAVE_DELAY_MS / 2;
    for (let elapsed = 0; elapsed < SAVE_MAX_WAIT_MS; elapsed += step) {
      draft.apply(setQuery(`q${elapsed}`));
      await vi.advanceTimersByTimeAsync(step);
    }
    expect(saveDraft).toHaveBeenCalledTimes(1);
  });

  it('sends one request at a time and then the latest graph', async () => {
    const draft = await open();
    let finish: (value: MetaResponse<DraftOut>) => void = () => undefined;
    vi.mocked(saveDraft).mockImplementationOnce(
      (_id, graph) =>
        new Promise((resolve) => {
          finish = () => resolve(draftOf(graph, 2));
        }),
    );
    draft.apply(setQuery('first'));
    await vi.advanceTimersByTimeAsync(SAVE_DELAY_MS);
    draft.apply(setQuery('second'));
    await vi.advanceTimersByTimeAsync(SAVE_DELAY_MS);
    expect(saveDraft).toHaveBeenCalledTimes(1);

    finish(draftOf(sampleGraph('chat'), 2));
    await settle();
    // 请求期间又改过：留着本地的图，回来以后用新的 ETag 存最新的
    expect(queryOf(draft.graph.value)).toBe('second');
    expect(saveDraft).toHaveBeenCalledTimes(2);
    expect(queryOf(vi.mocked(saveDraft).mock.calls[1]?.[1])).toBe('second');
    expect(vi.mocked(saveDraft).mock.calls[1]?.[2]).toBe('"draft-2"');
    expect(draft.dirty.value).toBe(false);
  });

  it('takes the graph from the response when nothing changed meanwhile', async () => {
    const draft = await open();
    const normalized = { ...sampleGraph('chat'), layout: { agent: { x: 1, y: 2 } } };
    vi.mocked(saveDraft).mockResolvedValueOnce(draftOf(normalized, 2));
    draft.apply(setQuery('x'));
    expect(await draft.flush()).toBe(true);
    expect(draft.graph.value).toEqual(normalized);
  });

  it('marks failed and retries on the next change', async () => {
    const draft = await open();
    vi.mocked(saveDraft).mockRejectedValueOnce(new TypeError('Failed to fetch'));
    draft.apply(setQuery('x'));
    expect(await draft.flush()).toBe(false);
    expect(draft.saveStatus.value).toBe('failed');
    expect(draft.dirty.value).toBe(true);

    draft.apply(setQuery('xy'));
    await vi.advanceTimersByTimeAsync(SAVE_DELAY_MS);
    expect(saveDraft).toHaveBeenCalledTimes(2);
    expect(draft.saveStatus.value).toBe('saved');
  });

  it('greys out changed fields until they are saved', async () => {
    const draft = await open();
    draft.apply(setQuery('x'));
    expect([...draft.staleFields.value]).toEqual([issueKey('agent', '/config/query')]);
    await draft.flush();
    expect(draft.staleFields.value.size).toBe(0);
  });
});

describe('useDraftEditor: rejected saves', () => {
  it('shows the issues of GRAPH_INVALID and does not resend the same graph', async () => {
    const draft = await open();
    const issues: Issue[] = [
      {
        code: 'NODE_ID_DUPLICATE',
        level: 'error',
        node_id: 'agent',
        path: null,
        message: '',
        params: {},
      },
    ];
    vi.mocked(saveDraft).mockRejectedValueOnce(problemOf(400, 'GRAPH_INVALID', { issues }));
    draft.apply(setQuery('x'));
    expect(await draft.flush()).toBe(false);
    expect(draft.issues.value).toEqual(issues);
    expect(draft.issueListOpen.value).toBe(true);
    expect(await draft.flush()).toBe(false);
    expect(saveDraft).toHaveBeenCalledTimes(1);
  });

  it('turns read-only for a draft it cannot handle', async () => {
    const draft = await open();
    vi.mocked(saveDraft).mockRejectedValueOnce(problemOf(400, 'DSL_VERSION_UNSUPPORTED'));
    draft.apply(setQuery('x'));
    await draft.flush();
    expect(draft.readonly.value).toBe(true);
    expect(document.body.textContent).toContain('不支持这个版本的图');
    const before = draft.graph.value;
    draft.apply(setQuery('y'));
    expect(draft.graph.value).toBe(before);
  });
});

describe('useDraftEditor: read-only and history', () => {
  it('ignores changes without edit permission', async () => {
    canEdit.value = false;
    const draft = await open();
    const before = draft.graph.value;
    draft.apply(setQuery('x'));
    expect(draft.readonly.value).toBe(true);
    expect(draft.graph.value).toBe(before);
    await vi.advanceTimersByTimeAsync(SAVE_MAX_WAIT_MS);
    expect(saveDraft).not.toHaveBeenCalled();
  });

  it('undoes, redoes and clears history on reload', async () => {
    const draft = await open();
    const original = draft.graph.value;
    draft.apply(setQuery('x'));
    expect(draft.canUndo.value).toBe(true);
    draft.undo();
    expect(draft.graph.value).toBe(original);
    expect(draft.canRedo.value).toBe(true);
    draft.redo();
    expect(queryOf(draft.graph.value)).toBe('x');

    await draft.reload();
    expect(draft.canUndo.value).toBe(false);
    expect(draft.canRedo.value).toBe(false);
    expect(draft.dirty.value).toBe(false);
    expect(draft.graph.value).toEqual(sampleGraph('chat'));
  });

  it('records focus requests', async () => {
    const draft = await open();
    const issue = { code: 'START_MISSING', level: 'error', message: '' } as Issue;
    draft.requestFocus(issue);
    expect(draft.focusRequest.value).toBe(issue);
    draft.clearFocus();
    expect(draft.focusRequest.value).toBeNull();
  });
});
