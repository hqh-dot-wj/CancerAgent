import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import openapiText from '../../../../../../../docs/api/openapi.json?raw';
import { findByText, flush, unmountAll } from '@/testing';
import {
  allDisabled,
  chainGraph,
  fieldError,
  lastCall,
  mountNode,
  pickVariable,
} from '@/workflow/controls/nodeTesting';
import type { AnyNode, ConditionItem, Graph, Issue, NodeOf } from '@/workflow/dsl/types';
import { CASES_MAX, type IfElseCase } from './ifElse';
import IfElseCard from './IfElseCard.vue';
import IfElsePanel from './IfElsePanel.vue';
import { moveItem, nextOutletId } from './outletIds';

vi.mock('@/workflow/canvas/OutletRow.vue', async () => {
  const { defineComponent, h } = await import('vue');
  return {
    default: defineComponent({
      name: 'OutletRowStub',
      props: { outletId: { type: String, required: true } },
      setup(props, { slots }) {
        return () =>
          h('div', { class: 'outlet-row', 'data-outlet': props.outletId }, slots.default?.());
      },
    }),
  };
});

const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

const schemas = (
  JSON.parse(openapiText) as {
    components: { schemas: Record<string, { properties: Record<string, { maxItems?: number }> }> };
  }
).components.schemas;

const START: AnyNode = {
  id: 'start',
  type: 'start',
  title: '',
  config: {
    inputs: [
      { name: 'query', label: '问题', type: 'string', required: true, description: '' },
      { name: 'vip', label: '会员', type: 'boolean', required: true, description: '' },
    ],
  },
};

function item(left: string | null, op: ConditionItem['op'], right: ConditionItem['right'] = null) {
  return { left: left ? { ref: ['start', left] } : null, op, right } as ConditionItem;
}

function branch(id: string, ...items: ConditionItem[]): IfElseCase {
  return { id, condition: { logic: 'and', items } };
}

function ifNode(cases: IfElseCase[]): NodeOf<'if_else'> {
  return { id: 'if_1', type: 'if_else', title: '', config: { cases } };
}

function graphOf(node: NodeOf<'if_else'>, handles: string[] = []): Graph {
  const graph = chainGraph('task', [START, node]);
  const edges = handles.map((handle) => ({ source: node.id, source_handle: handle, target: 'x' }));
  return { ...graph, edges: [...(graph.edges ?? []), ...edges] };
}

function setupPanel(
  node: NodeOf<'if_else'>,
  extra: Record<string, unknown> = {},
  handles: string[] = [],
) {
  const onApply = vi.fn();
  const graph = graphOf(node, handles);
  const mounted = mountNode(IfElsePanel, { graph, node, disabled: false, onApply, ...extra });
  return { ...mounted, onApply };
}

function buttons(root: HTMLElement, label: string): HTMLButtonElement[] {
  return [...root.querySelectorAll<HTMLButtonElement>(`button[aria-label="${label}"]`)];
}

const QUERY = branch('case_1', item('query', 'contains', { value: '退款' }));
const VIP = branch('case_2', item('vip', 'is_true'));

describe('if_else helpers', () => {
  it('caps the branches like the DSL schema', () => {
    expect(CASES_MAX).toBe(schemas.IfElseConfig?.properties.cases?.maxItems);
  });

  it('numbers new outlets past every id the node has used, edges included', () => {
    const graph = graphOf(ifNode([]), ['case_7', 'else']);
    expect(nextOutletId(graph, 'if_1', [], 'case')).toBe('case_8');
    expect(nextOutletId(graph, 'if_1', ['case_9', 'class_20'], 'case')).toBe('case_10');
    expect(nextOutletId(graph, 'other', ['case_2'], 'case')).toBe('case_3');
    expect(nextOutletId(chainGraph('task', [START]), 'if_1', [], 'class')).toBe('class_1');
  });

  it('moves an item and copies the list when the move is out of range', () => {
    expect(moveItem(['a', 'b', 'c'], 0, 2)).toEqual(['b', 'c', 'a']);
    expect(moveItem(['a', 'b', 'c'], 2, 1)).toEqual(['a', 'c', 'b']);
    expect(moveItem(['a', 'b'], 0, -1)).toEqual(['a', 'b']);
  });
});

describe('if_else node', () => {
  beforeEach(() => {
    listUsableModels.mockResolvedValue([]);
    listUsableRoutes.mockResolvedValue([]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('card has one outlet row per branch, then else', async () => {
    const node = ifNode([QUERY, branch('case_3', item(null, null)), VIP]);
    const { root } = mountNode(IfElseCard, { node, kind: 'task', cardGraph: graphOf(node) });
    await flush();
    const rows = [...root.querySelectorAll<HTMLElement>('.outlet-row')];
    expect(rows.map((row) => row.dataset.outlet)).toEqual(['case_1', 'case_3', 'case_2', 'else']);
    const text = (row: HTMLElement, part: string) =>
      row.querySelector(`.if-else-card__${part}`)?.textContent?.trim() ?? '';
    expect(rows.map((row) => [text(row, 'lead'), text(row, 'summary')])).toEqual([
      ['如果', '开始 / query 包含 退款'],
      ['否则如果', ''],
      ['否则如果', '开始 / vip 为真'],
      ['否则', ''],
    ]);
  });

  it('card joins comparisons with the group logic', async () => {
    const node = ifNode([
      {
        id: 'case_1',
        condition: {
          logic: 'or',
          items: [item('vip', 'is_true'), item('query', 'in', { value: ['a', 'b'] })],
        },
      },
    ]);
    const { root } = mountNode(IfElseCard, { node, kind: 'task', cardGraph: graphOf(node) });
    await flush();
    expect(root.querySelector('.if-else-card__summary')?.textContent?.trim()).toBe(
      '开始 / vip 为真 或 开始 / query 属于 a、b',
    );
  });

  it('panel adds a branch whose id the node has never used', async () => {
    const { root, onApply } = setupPanel(ifNode([QUERY]), {}, ['case_4']);
    await flush();
    findByText('添加分支', 'button', root)?.click();
    expect(lastCall(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'if_1',
      path: ['cases'],
      value: [QUERY, branch('case_5', item(null, null))],
    });
  });

  it('panel moves and removes branches as whole-list changes', async () => {
    const { root, onApply } = setupPanel(ifNode([QUERY, VIP]));
    await flush();
    expect(buttons(root, '上移')[0]?.disabled).toBe(true);
    expect(buttons(root, '下移')[1]?.disabled).toBe(true);
    buttons(root, '下移')[0]?.click();
    expect(lastCall(onApply)).toMatchObject({ path: ['cases'], value: [VIP, QUERY] });
    buttons(root, '上移')[1]?.click();
    expect(lastCall(onApply)).toMatchObject({ path: ['cases'], value: [VIP, QUERY] });
    buttons(root, '删除分支')[0]?.click();
    expect(lastCall(onApply)).toMatchObject({ path: ['cases'], value: [VIP] });
  });

  it('panel keeps at least one branch', async () => {
    const { root } = setupPanel(ifNode([QUERY]));
    await flush();
    expect(buttons(root, '删除分支')[0]?.disabled).toBe(true);
  });

  it('panel edits a condition under its branch path', async () => {
    const { onApply } = setupPanel(ifNode([QUERY, branch('case_2', item(null, null))]));
    await flush();
    await pickVariable('if_1', '/config/cases/1/condition/items/0/left', 'vip');
    expect(lastCall(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'if_1',
      path: ['cases', 1, 'condition', 'items', 0],
      value: item('vip', 'is_true'),
    });
  });

  it('panel shows the leads, the fixed else row and an empty state', async () => {
    const { root, props } = setupPanel(ifNode([QUERY, VIP]));
    await flush();
    const leads = [...root.querySelectorAll('.if-else-panel__lead')].map(
      (lead) => lead.textContent,
    );
    expect(leads).toEqual(['如果', '否则如果']);
    expect(root.querySelector('.if-else-panel__else')?.textContent).toBe('否则');
    props.node = ifNode([]);
    await flush();
    expect(findByText('暂无分支', 'p', root)).not.toBeUndefined();
  });

  it('panel shows issues under their fields', async () => {
    const issue = (path: string): Issue => ({
      code: 'FIELD_REQUIRED',
      level: 'error',
      message: 'x',
      node_id: 'if_1',
      path,
    });
    const paths = ['/config/cases', '/config/cases/0/condition/items/0/right'];
    setupPanel(ifNode([branch('case_1', item('query', 'eq'))]), { issues: paths.map(issue) });
    await vi.waitFor(() => {
      expect(paths.map((path) => fieldError('if_1', path))).toEqual([
        '必填项未填写',
        '必填项未填写',
      ]);
    });
  });

  it('read-only panel cannot be edited and emits nothing', async () => {
    const { root, onApply } = setupPanel(ifNode([QUERY, VIP]), { disabled: true });
    await flush();
    expect(allDisabled(root)).toBe(true);
    findByText('添加分支', 'button', root)?.click();
    buttons(root, '下移')[0]?.click();
    expect(onApply).not.toHaveBeenCalled();
  });
});
