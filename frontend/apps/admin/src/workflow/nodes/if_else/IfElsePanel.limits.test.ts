import { afterEach, describe, expect, it, vi } from 'vitest';
import { findByText, flush, unmountAll } from '@/testing';
import { chainGraph, lastCall, mountNode } from '@/workflow/controls/nodeTesting';
import type { AnyNode, NodeOf } from '@/workflow/dsl/types';
import { CASES_MAX, type IfElseCase } from './ifElse';
import IfElsePanel from './IfElsePanel.vue';

// 条件编辑器换成替身：这里只测分支列表的上限，满 10 个分支的真控件太重；条件编辑在 ConditionEditor.test.ts 里测
vi.mock('@/workflow/controls/ConditionEditor.vue', async () => {
  const { defineComponent, h } = await import('vue');
  return {
    default: defineComponent({
      name: 'ConditionEditorStub',
      inheritAttrs: false,
      setup() {
        return () => h('div', { class: 'condition-editor' });
      },
    }),
  };
});

const START: AnyNode = { id: 'start', type: 'start', title: '', config: { inputs: [] } };

function ifNode(count: number): NodeOf<'if_else'> {
  const cases = Array.from({ length: count }, (_, index): IfElseCase => ({
    id: `case_${index + 1}`,
    condition: { logic: 'and', items: [] },
  }));
  return { id: 'if_1', type: 'if_else', title: '', config: { cases } };
}

describe('if_else panel limits', () => {
  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('adds up to ten branches', async () => {
    const onApply = vi.fn();
    const node = ifNode(CASES_MAX - 1);
    const graph = chainGraph('task', [START, node]);
    const { root, props } = mountNode(IfElsePanel, { graph, node, disabled: false, onApply });
    await flush();
    const add = () => findByText('添加分支', 'button', root)?.closest('button');
    add()?.click();
    const added = lastCall(onApply) as { path: unknown; value: IfElseCase[] };
    expect(added.path).toEqual(['cases']);
    expect(added.value.map((item) => item.id).at(-1)).toBe(`case_${CASES_MAX}`);
    props.node = ifNode(CASES_MAX);
    await flush();
    expect(root.querySelectorAll('.condition-editor')).toHaveLength(CASES_MAX);
    expect(add()?.disabled).toBe(true);
  });
});
