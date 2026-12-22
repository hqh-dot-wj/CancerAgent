/**
 * 编排页签（BuildTab）测试里 SimpleForm 的替身（只给 *.test.ts 用）：
 * vi.mock('./SimpleForm.vue', () => import('@/workflow/canvas/testing/FormStub'))。
 * 根元素是按钮 .simple-form-stub，data-* 写着收到的 props，点一下改一个标题；
 * BuildTab 调 focusField 时转给 formStub.focusField，测试里替换它来断言。
 */
import { defineComponent, h, type PropType } from 'vue';
import type { LimitBounds } from '@/api/agents';
import type { Graph, Issue } from '@/workflow/dsl/types';

export interface FormStubCalls {
  focusField(nodeId: string | null, path: string | null): boolean;
}

/** 默认：定位不到字段 */
export const formStub: FormStubCalls = { focusField: () => false };

export default defineComponent({
  name: 'SimpleForm',
  props: {
    graph: { type: Object as PropType<Graph>, required: true },
    disabled: { type: Boolean, default: false },
    issues: { type: Array as PropType<readonly Issue[]>, default: undefined },
    limitBounds: { type: Object as PropType<LimitBounds | null>, default: null },
  },
  emits: ['apply'],
  setup(props, { emit, expose }) {
    expose({
      focusField: (nodeId: string | null, path: string | null) => formStub.focusField(nodeId, path),
    });
    return () =>
      h('button', {
        class: 'simple-form-stub',
        'data-disabled': String(props.disabled),
        'data-issues': String(props.issues?.length ?? 'none'),
        'data-bounds': String(Boolean(props.limitBounds)),
        onClick: () => emit('apply', { type: 'node.title', nodeId: 'agent', title: 'x' }),
      });
  },
});
