/**
 * IssueList（FA2a）的测试替身（只给 *.test.ts 用）：每个问题一个按钮，文字是问题码，点了 emit locate；
 * 收到的图写在 data-graph（图的 kind，没有图时为 none）。
 * vi.mock('@/workflow/editor/IssueList.vue', async () => ({
 *   default: (await import('./IssueListStub')).default,
 * }));
 */
import { defineComponent, h, type PropType } from 'vue';
import type { Graph, Issue } from '@/workflow/dsl/types';

export default defineComponent({
  name: 'IssueList',
  props: {
    issues: { type: Array as PropType<readonly Issue[]>, required: true },
    graph: { type: Object as PropType<Graph | null>, default: null },
  },
  emits: { locate: (issue: Issue) => Boolean(issue) },
  setup(props, { emit }) {
    return () =>
      h(
        'ul',
        { class: 'issue-list-stub', 'data-graph': props.graph?.kind ?? 'none' },
        props.issues.map((issue) =>
          h('li', [
            h(
              'button',
              { type: 'button', class: 'issue-stub', onClick: () => emit('locate', issue) },
              issue.code,
            ),
          ]),
        ),
      );
  },
});
