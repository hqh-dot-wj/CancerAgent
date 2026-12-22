/**
 * WorkflowCanvas（FC1）的测试替身（只给 *.test.ts 用）：收到的图（kind 和节点 id）、readonly 写在 data-* 上；
 * issues、limitBounds 没传时为 none，有没有 run 插槽写在 data-run-slot。
 * vi.mock('@/workflow/canvas/WorkflowCanvas.vue', async () => ({
 *   default: (await import('./WorkflowCanvasStub')).default,
 * }));
 */
import { defineComponent, h, type PropType } from 'vue';
import type { LimitBounds } from '@/api/agents';
import type { Graph, Issue } from '@/workflow/dsl/types';

export default defineComponent({
  name: 'WorkflowCanvas',
  props: {
    graph: { type: Object as PropType<Graph>, required: true },
    readonly: { type: Boolean, default: false },
    issues: { type: Array as PropType<readonly Issue[]>, default: undefined },
    limitBounds: { type: Object as PropType<LimitBounds | null>, default: undefined },
  },
  setup(props, { slots }) {
    return () =>
      h('div', {
        class: 'workflow-canvas-stub',
        'data-kind': props.graph.kind,
        'data-nodes': (props.graph.nodes ?? []).map((node) => node.id).join(','),
        'data-readonly': String(props.readonly),
        'data-issues': props.issues === undefined ? 'none' : String(props.issues.length),
        'data-limit-bounds': props.limitBounds === undefined ? 'none' : 'given',
        'data-run-slot': String(slots.run !== undefined),
      });
  },
});
