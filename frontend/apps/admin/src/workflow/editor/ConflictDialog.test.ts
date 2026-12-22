import type { MetaResponse } from '@agent-platform/api-client';
import { ProblemExtensionsError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { type Component, h, ref } from 'vue';
import { type AgentOut, type DraftOut, getAgent, getDraft, saveDraft } from '@/api/agents';
import { findByText, flush, mount, unmountAll } from '@/testing';
import { SAMPLE_LIMIT_BOUNDS, sampleGraph } from '@/testing/draftEditor';
import { findNode } from '../dsl/graph';
import type { Graph } from '../dsl/types';
import ConflictDialog from './ConflictDialog.vue';
import type { DraftEditor } from './context';
import { useDraftEditor } from './useDraftEditor';

vi.mock('@/api/agents', async (original) => ({
  ...(await original<typeof import('@/api/agents')>()),
  getDraft: vi.fn(),
  saveDraft: vi.fn(),
  getAgent: vi.fn(),
}));

const AGENT_ID = 'agent-1';
const SAVED_AT = '2026-12-20T06:03:09Z';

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

const ETAG_MISMATCH = new ProblemExtensionsError({
  type: 'about:blank',
  title: 'ETAG_MISMATCH',
  status: 412,
  code: 'ETAG_MISMATCH',
});

function queryOf(graph: Graph | null | undefined): unknown {
  return (findNode(graph, 'agent')?.config as { query?: unknown } | undefined)?.query;
}

/** 别人保存过的草稿：用户消息是 theirs */
function theirs(): Graph {
  const graph = sampleGraph('chat');
  const nodes = (graph.nodes ?? []).map((node) =>
    node.id === 'agent'
      ? ({ ...node, config: { ...node.config, query: 'theirs' } } as typeof node)
      : node,
  );
  return { ...graph, nodes };
}

let editor: DraftEditor;

const Host: Component = {
  setup() {
    editor = useDraftEditor(AGENT_ID, { canView: ref(true), canEdit: ref(true) });
    return () => h(ConflictDialog);
  },
};

function dialog(): HTMLElement | null {
  return document.querySelector<HTMLElement>('.conflict-dialog');
}

function visible(): boolean {
  const element = dialog();
  return element !== null && element.closest<HTMLElement>('.el-overlay')?.style.display !== 'none';
}

/** 打开编辑器、改一处，保存时 412 */
async function conflicted(): Promise<DraftEditor> {
  mount(Host, {});
  await flush();
  vi.mocked(saveDraft).mockRejectedValueOnce(ETAG_MISMATCH);
  editor.apply({ type: 'node.config', nodeId: 'agent', path: ['query'], value: 'mine' });
  expect(await editor.flush()).toBe(false);
  await vi.waitFor(() => expect(dialog()?.textContent).toContain('王五'));
  return editor;
}

beforeEach(() => {
  vi.mocked(getDraft).mockResolvedValue(draftOf(sampleGraph('chat'), 1));
  vi.mocked(saveDraft).mockImplementation(async (_id, graph) => draftOf(graph, 3));
  vi.mocked(getAgent).mockResolvedValue({
    id: AGENT_ID,
    draft_updated_at: SAVED_AT,
    draft_updated_by: { id: 'u-5', username: 'wangwu', display_name: '王五' },
  } as AgentOut);
});

afterEach(() => {
  unmountAll();
  vi.clearAllMocks();
});

describe('ConflictDialog', () => {
  it('says who saved the draft and when, with the risk next to the button', async () => {
    await conflicted();
    expect(getAgent).toHaveBeenCalledWith(AGENT_ID);
    const text = dialog()?.textContent ?? '';
    expect(text).toContain('草稿已被修改');
    expect(text).toMatch(/王五 于 2026-12-20 \d{2}:03:09 保存了草稿/);
    expect(text).toContain('对方的修改会被覆盖');
    expect(visible()).toBe(true);
    // 冲突时不再自动保存
    expect(saveDraft).toHaveBeenCalledTimes(1);
  });

  it('loads the latest draft and drops local changes', async () => {
    const draft = await conflicted();
    vi.mocked(getDraft).mockResolvedValue(draftOf(theirs(), 2));
    findByText('载入最新', 'button', dialog() ?? document.body)?.click();
    await vi.waitFor(() => expect(queryOf(draft.graph.value)).toBe('theirs'));
    expect(draft.dirty.value).toBe(false);
    expect(draft.canUndo.value).toBe(false);
    expect(draft.meta.value?.etag).toBe('"draft-2"');
    await vi.waitFor(() => expect(visible()).toBe(false));
  });

  it('overwrites with the local graph after reading the latest ETag', async () => {
    const draft = await conflicted();
    vi.mocked(getDraft).mockResolvedValue(draftOf(theirs(), 2));
    findByText('仍然保存', 'button', dialog() ?? document.body)?.click();
    await vi.waitFor(() => expect(saveDraft).toHaveBeenCalledTimes(2));
    const [, graph, etag] = vi.mocked(saveDraft).mock.calls[1] ?? [];
    expect(queryOf(graph)).toBe('mine');
    expect(etag).toBe('"draft-2"');
    await vi.waitFor(() => expect(draft.dirty.value).toBe(false));
    expect(queryOf(draft.graph.value)).toBe('mine');
    await vi.waitFor(() => expect(visible()).toBe(false));
  });

  it('stays open when the overwrite conflicts again', async () => {
    await conflicted();
    vi.mocked(saveDraft).mockRejectedValueOnce(ETAG_MISMATCH);
    findByText('仍然保存', 'button', dialog() ?? document.body)?.click();
    await vi.waitFor(() => expect(saveDraft).toHaveBeenCalledTimes(2));
    await flush();
    expect(visible()).toBe(true);
  });

  it('opens on reportConflict', async () => {
    mount(Host, {});
    await flush();
    editor.reportConflict();
    await vi.waitFor(() => expect(dialog()?.textContent).toContain('王五'));
  });

  it('renders nothing without a draft editor', async () => {
    mount(ConflictDialog, {});
    await flush();
    expect(dialog()).toBeNull();
  });
});
