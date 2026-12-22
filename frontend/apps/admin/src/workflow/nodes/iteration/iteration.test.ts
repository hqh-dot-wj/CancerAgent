import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flush, unmountAll } from '@/testing';
import {
  allDisabled,
  changeNumber,
  choose,
  lastCall,
  mountNode,
  openVariables,
  pickVariable,
  variableNames,
} from '@/workflow/controls/nodeTesting';
import type { AnyNode, Graph, NodeOf } from '@/workflow/dsl/types';
import { iterationSpec } from '.';
import IterationCard from './IterationCard.vue';
import IterationPanel from './IterationPanel.vue';

const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

const LIST_INPUT = { name: 'list', type: 'array[string]', label: '', description: '' };

function iterationNode(config: Partial<NodeOf<'iteration'>['config']> = {}): NodeOf<'iteration'> {
  return {
    id: 'iter_1',
    type: 'iteration',
    title: '逐条处理',
    config: { ...iterationSpec.defaultConfig({ kind: 'task' }), ...config },
  } as NodeOf<'iteration'>;
}

/** start → llm_1（总结）→ iter_1；迭代里 body → tpl_1 */
function graphWith(node: NodeOf<'iteration'>): Graph {
  const nodes: AnyNode[] = [
    { id: 'start', type: 'start', title: '', config: { inputs: [LIST_INPUT] } } as AnyNode,
    { id: 'llm_1', type: 'llm', title: '总结' } as AnyNode,
    node,
    { id: 'tpl_1', type: 'template', title: '拼接', parent_id: 'iter_1' } as AnyNode,
  ];
  const edges = [
    { source: 'start', source_handle: 'out', target: 'llm_1' },
    { source: 'llm_1', source_handle: 'out', target: 'iter_1' },
    { source: 'iter_1', source_handle: 'body', target: 'tpl_1' },
  ];
  return { dsl_version: 1, kind: 'task', conversation_variables: [], nodes, edges, layout: {} };
}

function setupPanel(node = iterationNode(), disabled = false) {
  const onApply = vi.fn();
  const mounted = mountNode(IterationPanel, { graph: graphWith(node), node, disabled, onApply });
  return { ...mounted, onApply };
}

describe('iteration node', () => {
  beforeEach(() => {
    listUsableModels.mockResolvedValue([]);
    listUsableRoutes.mockResolvedValue([]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('card shows the list by node name, and the parallelism when above one', async () => {
    const node = iterationNode({ items: { ref: ['llm_1', 'text'] }, parallelism: 3 });
    const { root } = mountNode(IterationCard, { node, kind: 'task', cardGraph: graphWith(node) });
    await flush();
    expect(root.querySelector('.summary-tags__tag')?.textContent?.trim()).toBe('总结 / text');
    expect(root.querySelector('.summary-tags__more')?.textContent?.trim()).toBe('并行 3');
  });

  it('lists only arrays for the list, from the iteration node itself', async () => {
    const { onApply } = setupPanel();
    await flush();
    // sys.department_names 也是数组
    expect(variableNames(await openVariables('iter_1', '/config/items'))).toEqual([
      'department_names',
      'list',
    ]);
    await pickVariable('iter_1', '/config/items', 'list');
    expect(lastCall(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'iter_1',
      path: ['items'],
      value: { ref: ['start', 'list'] },
    });
  });

  it('collects only outputs of the nodes inside the container', async () => {
    const { onApply } = setupPanel();
    await flush();
    // 外面的 llm_1.text、容器变量 item、index 都不列
    expect(variableNames(await openVariables('iter_1', '/config/output'))).toEqual(['output']);
    await pickVariable('iter_1', '/config/output', 'output');
    expect(lastCall(onApply)).toMatchObject({
      path: ['output'],
      value: { ref: ['tpl_1', 'output'] },
    });
  });

  it('edits the parallelism and what happens when an item fails', async () => {
    const { onApply } = setupPanel();
    await flush();
    changeNumber('并行数', '4');
    expect(lastCall(onApply)).toMatchObject({ path: ['parallelism'], value: 4 });
    await choose('某项出错时', '记为空');
    expect(lastCall(onApply)).toMatchObject({ path: ['on_item_error'], value: 'null' });
  });

  it('is read-only when disabled', async () => {
    const { root, onApply } = setupPanel(iterationNode(), true);
    await flush();
    expect(allDisabled(root)).toBe(true);
    expect(onApply).not.toHaveBeenCalled();
  });
});
