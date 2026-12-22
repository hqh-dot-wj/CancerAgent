import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import { flush, unmountAll } from '@/testing';
import { focusFieldIn } from '@/workflow/controls/fieldFocus';
import { resetKbNames } from '@/workflow/controls/kbNames';
import {
  allDisabled,
  chainGraph,
  changeNumber,
  choose,
  fieldError,
  lastCall,
  mountNode,
  stubLayout,
  typeTemplate,
} from '@/workflow/controls/nodeTesting';
import type { AnyNode, Issue, NodeOf } from '@/workflow/dsl/types';
import { knowledgeRetrievalSpec } from '.';
import KnowledgeRetrievalCard from './KnowledgeRetrievalCard.vue';
import KnowledgeRetrievalPanel from './KnowledgeRetrievalPanel.vue';

const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();
const listKnowledgeBases = vi.fn();
const getKnowledgeBase = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

vi.mock('@/api/knowledge', async (original) => ({
  ...(await original<typeof import('@/api/knowledge')>()),
  listKnowledgeBases: (...args: unknown[]) => listKnowledgeBases(...args),
  getKnowledgeBase: (...args: unknown[]) => getKnowledgeBase(...args),
}));

const NAMES: Record<string, string> = { 'kb-1': '制度', 'kb-2': '产品', 'kb-3': '售后' };

function kb(id: string): KnowledgeBaseOut {
  const name = NAMES[id] ?? id;
  return { id, name, status: 'active', my_actions: ['view', 'use'] } as unknown as KnowledgeBaseOut;
}

const START: AnyNode = { id: 'start', type: 'start', title: '', config: { inputs: [] } };

function krNode(kbIds: string[] = [], id = 'kb_1'): NodeOf<'knowledge_retrieval'> {
  const base = knowledgeRetrievalSpec.defaultConfig({ kind: 'task' });
  return { id, type: 'knowledge_retrieval', title: '', config: { ...base, kb_ids: kbIds } };
}

function setupPanel(node: NodeOf<'knowledge_retrieval'>, extra: Record<string, unknown> = {}) {
  const onApply = vi.fn();
  const graph = chainGraph('task', [START, node]);
  const mounted = mountNode(KnowledgeRetrievalPanel, {
    graph,
    node,
    disabled: false,
    onApply,
    ...extra,
  });
  return { ...mounted, onApply };
}

function op(path: string[], value: unknown) {
  return { type: 'node.config', nodeId: 'kb_1', path, value };
}

function cardText(root: HTMLElement): string[] {
  return [...root.querySelectorAll('.summary-tags > span')].map(
    (item) => item.textContent?.trim() ?? '',
  );
}

describe('knowledge retrieval node', () => {
  beforeEach(() => {
    stubLayout();
    listUsableModels.mockResolvedValue([]);
    listUsableRoutes.mockResolvedValue([]);
    listKnowledgeBases.mockResolvedValue({ items: [kb('kb-1'), kb('kb-2')], next_cursor: null });
    getKnowledgeBase.mockImplementation((id: string) => Promise.resolve(kb(id)));
  });

  afterEach(() => {
    unmountAll();
    resetKbNames();
    vi.clearAllMocks();
  });

  it('cards show the first two names and fetch each base once', async () => {
    const first = mountNode(KnowledgeRetrievalCard, {
      node: krNode(['kb-1', 'kb-2', 'kb-3']),
      kind: 'task',
    });
    const second = mountNode(KnowledgeRetrievalCard, {
      node: krNode(['kb-2'], 'kb_2'),
      kind: 'task',
    });
    await vi.waitFor(() => {
      expect(cardText(first.root)).toEqual(['制度', '产品', '等 3 个']);
    });
    expect(cardText(second.root)).toEqual(['产品']);
    expect(getKnowledgeBase.mock.calls.map(([id]) => id)).toEqual(['kb-1', 'kb-2']);
  });

  it('card without bases is empty', async () => {
    const { root } = mountNode(KnowledgeRetrievalCard, { node: krNode(), kind: 'task' });
    await flush();
    expect(root.querySelector('.summary-tags')).toBeNull();
    expect(getKnowledgeBase).not.toHaveBeenCalled();
  });

  it('panel edits the query and the bases at their DSL paths', async () => {
    const { onApply } = setupPanel(krNode(['kb-1']));
    await flush();
    typeTemplate('kb_1', '/config/query', '退货');
    expect(lastCall(onApply)).toEqual(op(['query'], '退货'));
    await choose('知识库', '产品');
    expect(lastCall(onApply)).toEqual(op(['kb_ids'], ['kb-1', 'kb-2']));
  });

  it('panel edits the retrieval options inside the collapse', async () => {
    const { onApply } = setupPanel(krNode(['kb-1']));
    await flush();
    changeNumber('返回条数', '5');
    expect(lastCall(onApply)).toEqual(op(['options', 'top_n'], 5));
  });

  it('opens the collapse to focus a field inside it', async () => {
    const { root } = setupPanel(krNode(['kb-1']));
    await flush();
    expect(root.querySelector('.el-collapse-item.is-active')).toBeNull();
    expect(focusFieldIn(root, 'kb_1', '/config/options/top_n')).toBe(true);
    await flush();
    expect(root.querySelector('.el-collapse-item.is-active')?.getAttribute('data-collapse')).toBe(
      'retrievalOptions',
    );
  });

  it('read-only panel cannot be edited and emits nothing', async () => {
    const { root, onApply } = setupPanel(krNode(['kb-1']), { disabled: true });
    await flush();
    expect(allDisabled(root)).toBe(true);
    changeNumber('返回条数', '5');
    expect(onApply).not.toHaveBeenCalled();
  });

  it('shows issues under their fields', async () => {
    const issue = (path: string): Issue => ({
      code: 'FIELD_REQUIRED',
      level: 'error',
      message: 'x',
      node_id: 'kb_1',
      path,
    });
    setupPanel(krNode(), { issues: [issue('/config/query'), issue('/config/kb_ids')] });
    await vi.waitFor(() => {
      expect(fieldError('kb_1', '/config/query')).toBe('必填项未填写');
    });
    expect(fieldError('kb_1', '/config/kb_ids')).toBe('必填项未填写');
  });
});
