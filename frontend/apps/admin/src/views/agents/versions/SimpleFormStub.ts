/**
 * SimpleForm（FA2b）的测试替身（只给 *.test.ts 用）：收到的图（kind 和节点 id）、disabled、
 * issues（没给时为 none）写在 data-* 上。
 * vi.mock('@/views/agents/build/SimpleForm.vue', async () => ({
 *   default: (await import('./SimpleFormStub')).default,
 * }));
 */
import { defineComponent, h, type PropType } from 'vue';
import type { LimitBounds } from '@/api/agents';
import type { Graph, Issue } from '@/workflow/dsl/types';

export default defineComponent({
  name: 'SimpleForm',
  props: {
    graph: { type: Object as PropType<Graph>, required: true },
    disabled: { type: Boolean, default: false },
    issues: { type: Array as PropType<readonly Issue[]>, default: undefined },
    limitBounds: { type: Object as PropType<LimitBounds | null>, default: null },
  },
  setup(props) {
    return () =>
      h('div', {
        class: 'simple-form-stub',
        'data-kind': props.graph.kind,
        'data-nodes': (props.graph.nodes ?? []).map((node) => node.id).join(','),
        'data-disabled': String(props.disabled),
        'data-issues': props.issues === undefined ? 'none' : String(props.issues.length),
      });
  },
});
