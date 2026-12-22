/**
 * 画布测试用的配置面板正文（只给 *.test.ts 用，经 testing/vueflow.ts 的 stubSpec 登记）：
 * - 根元素写着节点 id 和 disabled；
 * - 一个对得上问题的字段 /config/query（像 IssueFormItem 那样在根上写 data-issue-*），下面显示它的问题；
 * - 按钮「改名」emit 一个 node.title 操作（disabled 时不 emit，同真面板）。
 */
import { defineComponent, h, type PropType } from 'vue';
import { ISSUE_NODE_ATTR, ISSUE_PATH_ATTR } from '../../controls/fieldFocus';
import type { GraphOp } from '../../dsl/graph';
import type { AnyNode, Graph } from '../../dsl/types';
import { useFieldIssue } from '../../editor/issues';

export const STUB_FIELD_PATH = '/config/query';

export default defineComponent({
  name: 'PanelStub',
  props: {
    graph: { type: Object as PropType<Graph>, required: true },
    node: { type: Object as PropType<AnyNode>, required: true },
    disabled: { type: Boolean, required: true },
  },
  emits: { apply: (op: GraphOp) => Boolean(op) },
  setup(props, { emit }) {
    const issue = useFieldIssue(props.node.id, STUB_FIELD_PATH);
    function rename(): void {
      if (!props.disabled) {
        emit('apply', { type: 'node.title', nodeId: props.node.id, title: '改过的名字' });
      }
    }
    return () =>
      h(
        'div',
        {
          class: 'panel-stub',
          'data-node': props.node.id,
          'data-disabled': String(props.disabled),
        },
        [
          h(
            'div',
            {
              class: 'panel-stub__field',
              [ISSUE_NODE_ATTR]: props.node.id,
              [ISSUE_PATH_ATTR]: STUB_FIELD_PATH,
            },
            [
              h('input', { class: 'panel-stub__input', disabled: props.disabled }),
              h('span', { class: 'panel-stub__issue' }, issue.value?.message ?? ''),
            ],
          ),
          h('button', { type: 'button', onClick: rename }, '改名'),
        ],
      );
  },
});
