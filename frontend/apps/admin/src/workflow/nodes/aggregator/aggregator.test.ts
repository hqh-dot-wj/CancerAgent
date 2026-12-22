import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { findByText, flush, typeInto, unmountAll } from '@/testing';
import { newFieldDecl } from '@/workflow/controls/fieldDecl';
import {
  allDisabled,
  chainGraph,
  choose,
  fieldError,
  fieldOf,
  lastCall,
  mountNode,
  openVariables,
  pickVariable,
  variableNames,
} from '@/workflow/controls/nodeTesting';
import type { AnyNode, Issue, NodeOf, Ref as VarRef } from '@/workflow/dsl/types';
import AggregatorCard from './AggregatorCard.vue';
import AggregatorPanel from './AggregatorPanel.vue';
import type { AggregatorGroup } from './groups';

const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

const START: AnyNode = {
  id: 'start',
  type: 'start',
  title: '',
  config: {
    inputs: [
      newFieldDecl('city', 'string'),
      newFieldDecl('count', 'number'),
      newFieldDecl('tags', 'array[string]'),
    ],
  },
};
const LLM: AnyNode = { id: 'llm_1', type: 'llm', title: '总结' };

const CITY: VarRef = { ref: ['start', 'city'] };
const SUMMARY: VarRef = { ref: ['llm_1', 'text'] };
const TAGS: VarRef = { ref: ['start', 'tags'] };

function aggregator(groups?: AggregatorGroup[]): NodeOf<'aggregator'> {
  return { id: 'agg', type: 'aggregator', title: '', ...(groups ? { config: { groups } } : {}) };
}

function setupPanel(node: NodeOf<'aggregator'>, disabled = false) {
  const onApply = vi.fn();
  const graph = chainGraph('task', [START, LLM, node]);
  const mounted = mountNode(AggregatorPanel, { graph, node, disabled, onApply });
  return { ...mounted, onApply };
}

/** 每组末尾那个空的变量选择：点开，列出的变量 */
async function openAdd(root: HTMLElement, index: number): Promise<HTMLElement[]> {
  const group = root.querySelectorAll('.aggregator-group')[index];
  const trigger = group?.querySelector<HTMLElement>('.aggregator-group__add button');
  trigger?.click();
  await flush();
  const popup = document.getElementById(trigger?.getAttribute('aria-describedby') ?? '');
  return [...(popup?.querySelectorAll<HTMLElement>('.variable-picker__item') ?? [])];
}

function groupNames(root: HTMLElement): HTMLInputElement[] {
  return [...root.querySelectorAll<HTMLInputElement>('input[aria-label="组名"]')];
}

describe('aggregator node', () => {
  beforeEach(() => {
    listUsableModels.mockResolvedValue([]);
    listUsableRoutes.mockResolvedValue([]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('card lists the group names', async () => {
    const node = aggregator([
      { name: 'answer', mode: 'first', refs: [] },
      { name: '', mode: 'all', refs: [] },
    ]);
    const { root } = mountNode(AggregatorCard, { node, kind: 'task' });
    await flush();
    const tags = [...root.querySelectorAll('.summary-tags__tag')].map((tag) => tag.textContent);
    expect(tags.map((tag) => tag?.trim())).toEqual(['answer']);
  });

  it('a draft without groups shows the default group and writes the whole list on edit', async () => {
    const { root, onApply } = setupPanel(aggregator());
    await flush();
    expect(groupNames(root).map((input) => input.value)).toEqual(['output']);

    await pickVariable('agg', '/config/groups/0/refs', 'city');
    expect(lastCall(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'agg',
      path: ['groups'],
      value: [{ name: 'output', mode: 'first', refs: [CITY] }],
    });
  });

  it('edits the name and the mode cell by cell', async () => {
    const { root, onApply } = setupPanel(aggregator([{ name: 'output', mode: 'first', refs: [] }]));
    await flush();
    typeInto(groupNames(root)[0]!, 'Final Answer');
    expect(lastCall(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'agg',
      path: ['groups', 0, 'name'],
      value: 'finalanswer',
    });
    await choose('方式', '全部收集');
    expect(lastCall(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'agg',
      path: ['groups', 0, 'mode'],
      value: 'all',
    });
  });

  it('later refs follow the type of the first one; collecting all leaves out lists', async () => {
    const first = aggregator([{ name: 'output', mode: 'first', refs: [CITY] }]);
    const { root, onApply } = setupPanel(first);
    await flush();
    // 第一个随便选；后面的只列同类型的
    expect(variableNames(await openVariables('agg', '/config/groups/0/refs/0'))).toEqual(
      expect.arrayContaining(['city', 'count', 'tags', 'text']),
    );
    const later = await openAdd(root, 0);
    expect(variableNames(later)).toEqual(expect.arrayContaining(['city', 'text']));
    expect(variableNames(later)).not.toContain('count');
    expect(variableNames(later)).not.toContain('tags');
    later
      .find((item) => item.querySelector('.variable-picker__name')?.textContent === 'text')
      ?.click();
    await flush();
    expect(lastCall(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'agg',
      path: ['groups', 0, 'refs'],
      value: [CITY, SUMMARY],
    });
    unmountAll();

    const all = setupPanel(aggregator([{ name: 'output', mode: 'all', refs: [] }]));
    await flush();
    expect(variableNames(await openAdd(all.root, 0))).not.toContain('tags');
  });

  it('a ref whose type does not fit stays shown and marked', async () => {
    const node = aggregator([{ name: 'output', mode: 'first', refs: [CITY, TAGS] }]);
    const { root, onApply } = setupPanel(node);
    await flush();
    const selects = root.querySelectorAll('.aggregator-group .variable-select');
    expect(selects[1]?.classList.contains('is-invalid')).toBe(true);
    // 清除就是删掉这一个
    fieldOf('agg', '/config/groups/0/refs/1')
      ?.querySelector<HTMLButtonElement>('.variable-select__icon.is-clear')
      ?.click();
    expect(lastCall(onApply)).toMatchObject({ path: ['groups', 0, 'refs'], value: [CITY] });
  });

  it('adds and removes groups; the last one stays', async () => {
    const one = aggregator([{ name: 'output', mode: 'first', refs: [] }]);
    const { root, onApply } = setupPanel(one);
    await flush();
    const remove = root.querySelector<HTMLButtonElement>('button[aria-label="删除分组"]');
    expect(remove?.disabled).toBe(true);
    findByText('添加分组', 'button', root)?.click();
    expect(lastCall(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'agg',
      path: ['groups'],
      value: [
        { name: 'output', mode: 'first', refs: [] },
        { name: 'output_1', mode: 'first', refs: [] },
      ],
    });
    unmountAll();

    const two = aggregator([
      { name: 'a', mode: 'first', refs: [] },
      { name: 'b', mode: 'all', refs: [] },
    ]);
    const second = setupPanel(two);
    await flush();
    second.root.querySelectorAll<HTMLButtonElement>('button[aria-label="删除分组"]')[0]?.click();
    expect(lastCall(second.onApply)).toMatchObject({
      path: ['groups'],
      value: [{ name: 'b', mode: 'all', refs: [] }],
    });
  });

  it('stops adding at ten groups and ten refs', async () => {
    const refs = Array.from({ length: 10 }, () => CITY);
    const groups = Array.from({ length: 10 }, (_, i) => ({
      name: `g${i}`,
      mode: 'first' as const,
      refs: i === 0 ? refs : [],
    }));
    const { root } = setupPanel(aggregator(groups));
    await flush();
    expect(findByText('添加分组', 'button', root)?.hasAttribute('disabled')).toBe(true);
    const first = root.querySelectorAll('.aggregator-group')[0];
    expect(first?.querySelector('.aggregator-group__add')).toBeNull();
    expect(root.querySelectorAll('.aggregator-group__add')).toHaveLength(groups.length - 1);
  });

  it('marks duplicate names in place and server issues by path', async () => {
    const node = aggregator([
      { name: 'output', mode: 'first', refs: [] },
      { name: 'output', mode: 'first', refs: [] },
    ]);
    const issues: Issue[] = [
      {
        code: 'REF_TYPE_MISMATCH',
        level: 'error',
        message: 'x',
        node_id: 'agg',
        path: '/config/groups/0/refs',
      },
    ];
    const onApply = vi.fn();
    const graph = chainGraph('task', [START, LLM, node]);
    mountNode(AggregatorPanel, { graph, node, disabled: false, onApply, issues });
    await vi.waitFor(() => {
      expect(fieldError('agg', '/config/groups/1/name')).toBe('重名');
    });
    expect(fieldError('agg', '/config/groups/0/name')).toBe('');
    expect(fieldOf('agg', '/config/groups/0/refs')?.classList.contains('is-error')).toBe(true);
  });

  it('is read-only when disabled', async () => {
    const { root, onApply } = setupPanel(
      aggregator([{ name: 'output', mode: 'first', refs: [CITY] }]),
      true,
    );
    await flush();
    expect(allDisabled(root)).toBe(true);
    findByText('添加分组', 'button', root)?.click();
    expect(onApply).not.toHaveBeenCalled();
  });
});
