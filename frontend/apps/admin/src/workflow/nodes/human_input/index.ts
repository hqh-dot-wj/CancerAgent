import { Stamp } from '@element-plus/icons-vue';
import { handlesOf, outputsOf } from '../../dsl/nodeIo';
import { registerNode } from '../registry';
import { defineNodeSpec, type OutletSpec } from '../spec';
import { HUMAN_INPUT_TIMEOUT_DEFAULT_MINUTES } from './humanInput';
import HumanInputCard from './HumanInputCard.vue';
import HumanInputPanel from './HumanInputPanel.vue';

export { HUMAN_INPUT_TIMEOUT_DEFAULT_MINUTES };

/**
 * 人工输入（agent-v1.md 第 3.3、5.3 节）：运行停下来等发起人填表、点按钮，按按钮走出口，超时走 timeout。
 * 后端是 app/agent/dsl/nodes/human_input.py；默认配置同共用样例 default-configs.json（还没有按钮）。
 * 出口是各按钮的 id，显示名是按钮名；最后是 timeout。不能放进容器。
 */
export const humanInputSpec = defineNodeSpec({
  type: 'human_input',
  milestone: 'M2.3',
  icon: Stamp,
  idPrefix: 'human',
  kinds: ['chat', 'task'],
  allowInContainer: false,
  supportsErrorPolicy: false,
  defaultConfig: () => ({
    title: '',
    content: '',
    fields: [],
    actions: [],
    timeout_minutes: HUMAN_INPUT_TIMEOUT_DEFAULT_MINUTES,
  }),
  outlets: (config) => {
    const actions = config.actions ?? [];
    return handlesOf('human_input', config).map((id, index): OutletSpec => {
      const label = actions[index]?.label;
      return label ? { id, label } : { id };
    });
  },
  outputs: (config, ctx) => outputsOf('human_input', config, ctx.kind),
  card: HumanInputCard,
  panel: HumanInputPanel,
});

registerNode(humanInputSpec);
