import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { findByText, flush, typeInto, unmountAll } from '@/testing';
import {
  allDisabled,
  chainGraph,
  fieldError,
  fieldOf,
  lastCall,
  mountNode,
  pickVariable,
} from '@/workflow/controls/nodeTesting';
import type { AnyNode, Issue, NodeConfigOf, NodeOf } from '@/workflow/dsl/types';
import EndCard from './EndCard.vue';
import EndPanel from './EndPanel.vue';

const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

type EndOutputs = NonNullable<NodeConfigOf<'end'>['outputs']>;

const START: AnyNode = { id: 'start', type: 'start', title: '', config: { inputs: [] } };
const LLM: AnyNode = { id: 'llm_1', type: 'llm', title: '总结' };

function endNode(outputs: EndOutputs): NodeOf<'end'> {
  return { id: 'end', type: 'end', title: '', config: { outputs } };
}

function setupPanel(node: NodeOf<'end'>, extra: Record<string, unknown> = {}) {
  const onApply = vi.fn();
  const graph = chainGraph('task', [START, LLM, node]);
  const mounted = mountNode(EndPanel, { graph, node, disabled: false, onApply, ...extra });
  return { ...mounted, onApply };
}

function names(root: HTMLElement): HTMLInputElement[] {
  return [...root.querySelectorAll<HTMLInputElement>('input[aria-label="输出名"]')];
}

function removeButtons(root: HTMLElement): HTMLButtonElement[] {
  return [...root.querySelectorAll<HTMLButtonElement>('button[aria-label="删除"]')];
}

const SUMMARY: EndOutputs = [{ name: 'summary', value: { ref: ['llm_1', 'text'] } }];

describe('end node', () => {
  beforeEach(() => {
    listUsableModels.mockResolvedValue([]);
    listUsableRoutes.mockResolvedValue([]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('card lists the output names', async () => {
    const node = endNode([...SUMMARY, { name: '', value: null }, { name: 'score', value: null }]);
    const { root } = mountNode(EndCard, { node, kind: 'task' });
    await flush();
    const tags = [...root.querySelectorAll('.summary-tags__tag')].map((tag) => tag.textContent);
    expect(tags.map((tag) => tag?.trim())).toEqual(['summary', 'score']);
  });

  it('panel shows the referenced variable by node name', async () => {
    const { root } = setupPanel(endNode(SUMMARY));
    await flush();
    expect(root.querySelector('.variable-select__value')?.textContent).toBe('总结 / text');
  });

  it('panel edits names and values cell by cell', async () => {
    const { root, onApply } = setupPanel(endNode(SUMMARY));
    await flush();
    typeInto(names(root)[0]!, 'Final Summary');
    expect(lastCall(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'end',
      path: ['outputs', 0, 'name'],
      value: 'finalsummary',
    });
    await pickVariable('end', '/config/outputs/0/value', 'text');
    expect(lastCall(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'end',
      path: ['outputs', 0, 'value'],
      value: { ref: ['llm_1', 'text'] },
    });
    root.querySelector<HTMLButtonElement>('.variable-select__icon.is-clear')?.click();
    expect(lastCall(onApply)).toMatchObject({ path: ['outputs', 0, 'value'], value: null });
  });

  it('panel adds and removes rows as whole-list changes', async () => {
    const { root, onApply } = setupPanel(endNode([...SUMMARY, { name: 'output_1', value: null }]));
    await flush();
    findByText('添加', 'button', root)?.click();
    expect(lastCall(onApply)).toMatchObject({
      path: ['outputs'],
      value: [...SUMMARY, { name: 'output_1', value: null }, { name: 'output_2', value: null }],
    });
    removeButtons(root)[0]?.click();
    expect(lastCall(onApply)).toMatchObject({
      path: ['outputs'],
      value: [{ name: 'output_1', value: null }],
    });
  });

  it('the last row cannot be removed', async () => {
    const { root, onApply } = setupPanel(endNode(SUMMARY));
    await flush();
    expect(removeButtons(root)[0]?.disabled).toBe(true);
    expect(onApply).not.toHaveBeenCalled();
  });

  it('marks duplicate names in place', async () => {
    const { root } = setupPanel(endNode([...SUMMARY, { name: 'summary', value: null }]));
    await vi.waitFor(() => {
      const errors = [...root.querySelectorAll('.el-form-item__error')];
      expect(errors.map((item) => item.textContent?.trim())).toEqual(['重名']);
    });
    expect(fieldError('end', '/config/outputs/1/name')).toBe('重名');
  });

  it('shows an empty state when there are no outputs', async () => {
    const { root } = setupPanel(endNode([]));
    await flush();
    expect(findByText('暂无输出', 'p', root)).not.toBeNull();
  });

  it('read-only panel cannot be edited and emits nothing', async () => {
    const { root, onApply } = setupPanel(endNode(SUMMARY), { disabled: true });
    await flush();
    expect(allDisabled(root)).toBe(true);
    expect(root.querySelector('.variable-select__icon.is-clear')).toBeNull();
    findByText('添加', 'button', root)?.click();
    expect(onApply).not.toHaveBeenCalled();
  });

  it('shows issues under their cells', async () => {
    const issues: Issue[] = [
      {
        code: 'FIELD_REQUIRED',
        level: 'error',
        message: 'x',
        node_id: 'end',
        path: '/config/outputs/0/value',
      },
      {
        code: 'FIELD_REQUIRED',
        level: 'error',
        message: 'x',
        node_id: 'end',
        path: '/config/outputs',
      },
    ];
    setupPanel(endNode(SUMMARY), { issues });
    await vi.waitFor(() => {
      expect(fieldError('end', '/config/outputs/0/value')).toBe('必填项未填写');
    });
    expect(fieldOf('end', '/config/outputs')?.classList.contains('is-error')).toBe(true);
  });
});
