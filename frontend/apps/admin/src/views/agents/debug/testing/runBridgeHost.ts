/**
 * 调试面板测试用（只给 *.test.ts 用）：编排页签建桥并 provide，测试里用一个宿主组件代替它，
 * 收到的 props 原样传给被测组件。
 * @example
 * const bridge = createRunBridge();
 * mount(withRunBridge(DebugPanel, bridge), { agent }, {}, { provide: [provideFakeEditor(editor)] });
 */
import { type Component, defineComponent, h } from 'vue';
import { provideRunBridge, type RunBridge } from '@/workflow/canvas/runBridge';

export function withRunBridge(child: Component, bridge: RunBridge): Component {
  return defineComponent({
    name: 'RunBridgeHost',
    inheritAttrs: false,
    setup(_props, { attrs }) {
      provideRunBridge(bridge);
      return () => h(child, attrs);
    },
  });
}
