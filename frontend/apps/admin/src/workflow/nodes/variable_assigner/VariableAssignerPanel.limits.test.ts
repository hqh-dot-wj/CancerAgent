import { afterEach, describe, expect, it, vi } from 'vitest';
import { findByText, flush, unmountAll } from '@/testing';
import { chainGraph, lastCall, mountNode } from '@/workflow/controls/nodeTesting';
import type { AnyNode, NodeOf } from '@/workflow/dsl/types';
import { ASSIGNMENTS_MAX, type Assignment, newAssignment } from './assignments';
import VariableAssignerPanel from './VariableAssignerPanel.vue';

// 行换成替身：这里只测列表的上限，满 20 行的真控件太重；行里的控件在 variableAssigner.test.ts 里测
vi.mock('./AssignmentRow.vue', async () => {
  const { defineComponent, h } = await import('vue');
  return {
    default: defineComponent({
      name: 'AssignmentRowStub',
      inheritAttrs: false,
      setup() {
        return () => h('div', { class: 'assignment-row' });
      },
    }),
  };
});

const START: AnyNode = { id: 'start', type: 'start', title: '', config: { inputs: [] } };
const ROW: Assignment = { variable: 'count', op: 'clear', value: null };

function assigner(count: number): NodeOf<'variable_assigner'> {
  const items = Array.from({ length: count }, () => ROW);
  return { id: 'var_1', type: 'variable_assigner', title: '', config: { items } };
}

describe('variable_assigner panel limits', () => {
  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('adds up to twenty rows', async () => {
    const onApply = vi.fn();
    const node = assigner(ASSIGNMENTS_MAX - 1);
    const graph = chainGraph('chat', [START, node]);
    const { root, props } = mountNode(VariableAssignerPanel, {
      graph,
      node,
      disabled: false,
      onApply,
    });
    await flush();
    const add = () => findByText('添加赋值', 'button', root)?.closest('button');
    add()?.click();
    expect(lastCall(onApply)).toMatchObject({
      path: ['items'],
      value: [...(node.config?.items ?? []), newAssignment()],
    });
    props.node = assigner(ASSIGNMENTS_MAX);
    await flush();
    expect(root.querySelectorAll('.assignment-row')).toHaveLength(ASSIGNMENTS_MAX);
    expect(add()?.disabled).toBe(true);
  });
});
