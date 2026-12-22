/**
 * 编排页签（BuildTab）测试里 WorkflowCanvas 的替身（只给 *.test.ts 用）：
 * vi.mock('@/workflow/canvas/WorkflowCanvas.vue', () => import('@/workflow/canvas/testing/CanvasStub'))。
 * 根元素 .canvas-stub 的 data-* 写着收到的 props；三个按钮分别模拟画布上的操作：
 * .canvas-stub__test 经运行桥试跑 agent，.canvas-stub__panel 打开节点面板，.canvas-stub__apply 改一个标题。
 * BuildTab 调 focusField、arrange 时转给 canvasStub 上的同名函数，测试里替换它们来断言。
 */
import { defineComponent, h, type PropType, ref } from 'vue';
import type { LimitBounds } from '@/api/agents';
import type { Graph, Issue } from '@/workflow/dsl/types';
import { useRunBridge } from '../runBridge';

export interface CanvasStubCalls {
  focusField(nodeId: string | null, path: string | null): boolean;
  arrange(): void;
}

/** 默认：定位不到字段，整理什么都不做 */
export const canvasStub: CanvasStubCalls = {
  focusField: () => false,
  arrange: () => undefined,
};

export default defineComponent({
  name: 'WorkflowCanvas',
  props: {
    graph: { type: Object as PropType<Graph>, required: true },
    readonly: { type: Boolean, default: false },
    issues: { type: Array as PropType<readonly Issue[]>, default: () => [] },
    limitBounds: { type: Object as PropType<LimitBounds | null>, default: null },
  },
  emits: ['apply'],
  setup(props, { emit, expose, slots }) {
    const bridge = useRunBridge();
    const settingsOpen = ref(false);
    const panelOpen = ref(false);
    expose({
      focusField: (nodeId: string | null, path: string | null) =>
        canvasStub.focusField(nodeId, path),
      arrange: () => canvasStub.arrange(),
      toggleSettings: () => {
        settingsOpen.value = !settingsOpen.value;
      },
      closePanel: () => {
        panelOpen.value = false;
        settingsOpen.value = false;
      },
      settingsOpen,
      panelOpen,
    });
    return () =>
      h(
        'div',
        {
          class: 'canvas-stub',
          'data-readonly': String(props.readonly),
          'data-issues': String(props.issues.length),
          'data-bounds': String(props.limitBounds !== null),
          'data-run': String(slots.run !== undefined),
          'data-panel': String(panelOpen.value),
        },
        [
          h('button', { class: 'canvas-stub__test', onClick: () => bridge?.testNode('agent') }),
          h('button', {
            class: 'canvas-stub__panel',
            onClick: () => {
              panelOpen.value = true;
            },
          }),
          h('button', {
            class: 'canvas-stub__apply',
            onClick: () => emit('apply', { type: 'node.title', nodeId: 'agent', title: 'x' }),
          }),
        ],
      );
  },
});
