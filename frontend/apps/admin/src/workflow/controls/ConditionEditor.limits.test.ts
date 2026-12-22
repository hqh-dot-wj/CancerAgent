import { afterEach, describe, expect, it, vi } from 'vitest';
import { findByText, flush, unmountAll } from '@/testing';
import type { AnyNode, Condition } from '../dsl/types';
import { CONDITION_ITEMS_MAX, newConditionItem } from './conditionRules';
import ConditionEditor from './ConditionEditor.vue';
import { chainGraph, lastCall, mountNode } from './nodeTesting';

// 行换成替身：这里只测行数的上限，满 10 行的真控件太重；行里的控件在 ConditionEditor.test.ts 里测
vi.mock('./ConditionRow.vue', async () => {
  const { defineComponent, h } = await import('vue');
  return {
    default: defineComponent({
      name: 'ConditionRowStub',
      inheritAttrs: false,
      setup() {
        return () => h('div', { class: 'condition-row' });
      },
    }),
  };
});

const START: AnyNode = { id: 'start', type: 'start', title: '', config: { inputs: [] } };
const IF_NODE: AnyNode = { id: 'if_1', type: 'if_else', title: '', config: { cases: [] } };

function condition(count: number): Condition {
  return { logic: 'and', items: Array.from({ length: count }, newConditionItem) };
}

describe('ConditionEditor limits', () => {
  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('adds up to ten rows', async () => {
    const onApply = vi.fn();
    const { root, props } = mountNode(ConditionEditor, {
      nodeId: 'if_1',
      graph: chainGraph('task', [START, IF_NODE]),
      base: ['cases', 0, 'condition'],
      condition: condition(CONDITION_ITEMS_MAX - 1),
      onApply,
    });
    await flush();
    const add = () => findByText('添加条件', 'button', root)?.closest('button');
    add()?.click();
    expect(lastCall(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'if_1',
      path: ['cases', 0, 'condition', 'items'],
      value: condition(CONDITION_ITEMS_MAX).items,
    });
    props.condition = condition(CONDITION_ITEMS_MAX);
    await flush();
    expect(root.querySelectorAll('.condition-row')).toHaveLength(CONDITION_ITEMS_MAX);
    expect(add()?.disabled).toBe(true);
  });
});
