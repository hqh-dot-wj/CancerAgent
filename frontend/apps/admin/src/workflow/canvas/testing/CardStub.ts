/**
 * 画布测试用的卡片正文（只给 *.test.ts 用，经 testing/vueflow.ts 的 stubSpec 登记）：写出节点 id；
 * 出口不止一个 out 时（条件分支、问题分类）每个出口一行 OutletRow，和真的卡片一样。
 */
import { defineComponent, h, type PropType } from 'vue';
import { HANDLE_OUT, nodeHandles } from '../../dsl/nodeIo';
import type { AgentKind, AnyNode } from '../../dsl/types';
import OutletRow from '../OutletRow.vue';

/** 卡片自己画的出口：只有一个 out 时由外框画，这里不画 */
function cardOutlets(node: AnyNode): string[] {
  const handles = nodeHandles(node) ?? [];
  return handles.length === 1 && handles[0] === HANDLE_OUT ? [] : handles;
}

export default defineComponent({
  name: 'CardStub',
  props: {
    node: { type: Object as PropType<AnyNode>, required: true },
    kind: { type: String as PropType<AgentKind>, required: true },
  },
  setup(props) {
    return () =>
      h('div', { class: 'card-stub', 'data-kind': props.kind }, [
        h('span', props.node.id),
        ...cardOutlets(props.node).map((id) => h(OutletRow, { key: id, outletId: id }, () => id)),
      ]);
  },
});
