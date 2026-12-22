/**
 * 编排页签（BuildTab）测试里 DebugPanel 的替身（只给 *.test.ts 用）：
 * vi.mock('../debug/DebugPanel.vue', () => import('@/workflow/canvas/testing/DebugPanelStub'))。
 * 和真的调试面板一样，挂载时在运行桥上登记试跑、从这里运行（都能点，点了什么也不做），卸载时撤掉。
 */
import { defineComponent, h, onUnmounted, ref } from 'vue';
import { useRunBridge } from '../runBridge';

export default defineComponent({
  name: 'DebugPanel',
  props: { agent: { type: Object, required: true } },
  setup() {
    const unregister = useRunBridge()?.register({
      testNode: () => undefined,
      runFrom: () => undefined,
      canTest: ref(true),
      canRunFrom: ref(true),
    });
    onUnmounted(() => unregister?.());
    return () => h('div', { class: 'debug-stub' });
  },
});
