import { EditPen } from '@element-plus/icons-vue';
import { handlesOf, outputsOf } from '../../dsl/nodeIo';
import { registerNode } from '../registry';
import { defineNodeSpec } from '../spec';
import VariableAssignerCard from './VariableAssignerCard.vue';
import VariableAssignerPanel from './VariableAssignerPanel.vue';

/**
 * 变量赋值（agent-v1.md 第 3.2 节）：改写会话变量，本轮运行成功结束时才写回会话。只有对话型能用。
 * 后端是 app/agent/dsl/nodes/variable_assigner.py；默认配置同共用样例 default-configs.json（还没有赋值）。
 * 出口 out，没有输出。
 */
export const variableAssignerSpec = defineNodeSpec({
  type: 'variable_assigner',
  milestone: 'M2.2',
  icon: EditPen,
  idPrefix: 'var',
  kinds: ['chat'],
  allowInContainer: true,
  supportsErrorPolicy: false,
  defaultConfig: () => ({ items: [] }),
  outlets: (config) => handlesOf('variable_assigner', config).map((id) => ({ id })),
  outputs: (config, ctx) => outputsOf('variable_assigner', config, ctx.kind),
  card: VariableAssignerCard,
  panel: VariableAssignerPanel,
});

registerNode(variableAssignerSpec);
