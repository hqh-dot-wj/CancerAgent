import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { findByText, flush, typeInto, unmountAll } from '@/testing';
import {
  choose,
  fieldError,
  inputOf,
  lastCall,
  mountNode,
  openVariables,
  variableNames,
} from '@/workflow/controls/nodeTesting';
import type { AnyNode, Graph, NodeOf } from '@/workflow/dsl/types';
import { loopSpec } from '.';
import LoopCard from './LoopCard.vue';
import LoopPanel from './LoopPanel.vue';

const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

type LoopConfig = NonNullable<NodeOf<'loop'>['config']>;

const COUNT = { name: 'count', type: 'number' as const, initial: { value: 0 } };

function loopNode(config: Partial<LoopConfig> = {}): NodeOf<'loop'> {
  return {
    id: 'loop_1',
    type: 'loop',
    title: '',
    config: { ...loopSpec.defaultConfig({ kind: 'task' }), ...config },
  } as NodeOf<'loop'>;
}

/** start → llm_1（总结）→ loop_1；循环里 body → http_1（HTTP 请求，有 number 的 status_code） */
function graphWith(node: NodeOf<'loop'>): Graph {
  const nodes: AnyNode[] = [
    { id: 'start', type: 'start', title: '', config: { inputs: [] } } as AnyNode,
    { id: 'llm_1', type: 'llm', title: '总结' } as AnyNode,
    node,
    { id: 'http_1', type: 'http_request', title: '', parent_id: 'loop_1' } as AnyNode,
  ];
  const edges = [
    { source: 'start', source_handle: 'out', target: 'llm_1' },
    { source: 'llm_1', source_handle: 'out', target: 'loop_1' },
    { source: 'loop_1', source_handle: 'body', target: 'http_1' },
  ];
  return { dsl_version: 1, kind: 'task', conversation_variables: [], nodes, edges, layout: {} };
}

function setupPanel(node = loopNode()) {
  const onApply = vi.fn();
  const mounted = mountNode(LoopPanel, { graph: graphWith(node), node, disabled: false, onApply });
  return { ...mounted, onApply };
}

describe('loop node', () => {
  beforeEach(() => {
    listUsableModels.mockResolvedValue([]);
    listUsableRoutes.mockResolvedValue([]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('card lists the loop variables and the round limit', async () => {
    const node = loopNode({ variables: [COUNT, { name: '', type: 'string' }], max_iterations: 5 });
    const { root } = mountNode(LoopCard, { node, kind: 'task' });
    await flush();
    const tags = [...root.querySelectorAll('.summary-tags__tag')].map((tag) => tag.textContent);
    expect(tags.map((tag) => tag?.trim())).toEqual(['count']);
    expect(root.textContent).toContain('最多 5 轮');
  });

  it('adds loop variables and marks reserved names in place', async () => {
    const { root, onApply } = setupPanel(loopNode({ variables: [COUNT] }));
    await flush();
    findByText('添加循环变量', 'button', root)?.click();
    expect(lastCall(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'loop_1',
      path: ['variables'],
      value: [COUNT, { name: 'var_1', type: 'string', initial: null }],
    });
    const name = inputOf('名称');
    if (name) {
      typeInto(name, 'Total');
    }
    expect(lastCall(onApply)).toMatchObject({ path: ['variables', 0, 'name'], value: 'total' });
  });

  it('shows reserved names and clears the initial value when the type changes', async () => {
    const { onApply } = setupPanel(loopNode({ variables: [{ ...COUNT, name: 'index' }] }));
    await vi.waitFor(() => {
      expect(fieldError('loop_1', '/config/variables/0/name')).toBe('保留名');
    });
    await choose('类型', '文本');
    expect(lastCall(onApply)).toMatchObject({
      path: ['variables', 0],
      value: { name: 'index', type: 'string', initial: null },
    });
  });

  it('adds and removes the stop condition, with candidates from inside the loop', async () => {
    const { root, onApply } = setupPanel(loopNode({ variables: [COUNT] }));
    await flush();
    findByText('添加结束条件', 'button', root)?.click();
    expect(lastCall(onApply)).toMatchObject({
      path: ['break_condition'],
      value: { logic: 'and', items: [{ left: null, op: null, right: null }] },
    });
    unmountAll();
    const condition = { logic: 'and' as const, items: [{ left: null, op: null, right: null }] };
    const next = setupPanel(loopNode({ variables: [COUNT], break_condition: condition }));
    await flush();
    const names = variableNames(
      await openVariables('loop_1', '/config/break_condition/items/0/left'),
    );
    expect(names).toEqual(expect.arrayContaining(['text', 'status_code', 'index', 'count']));
    next.root.querySelector<HTMLButtonElement>('button[aria-label="删除结束条件"]')?.click();
    expect(lastCall(next.onApply)).toMatchObject({ path: ['break_condition'], value: null });
  });

  it('updates a loop variable from the nodes inside, with the same type only', async () => {
    const update = { variable: 'count', value: null };
    const { root, onApply } = setupPanel(loopNode({ variables: [COUNT], updates: [update] }));
    await flush();
    // llm_1.text 在容器外，http_1 的 headers、body 类型不对
    const names = variableNames(await openVariables('loop_1', '/config/updates/0/value'));
    expect(names).toEqual(['status_code', 'index', 'count']);
    findByText('添加更新', 'button', root)?.click();
    expect(lastCall(onApply)).toMatchObject({
      path: ['updates'],
      value: [update, { variable: '', value: null }],
    });
  });
});
