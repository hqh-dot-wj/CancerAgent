import { Files } from '@element-plus/icons-vue';
import { handlesOf, outputsOf } from '../../dsl/nodeIo';
import { registerNode } from '../registry';
import { defineNodeSpec } from '../spec';
import SubflowCard from './SubflowCard.vue';
import SubflowPanel from './SubflowPanel.vue';
import { emptySubflowConfig } from './subflowConfig';

/**
 * 子流程节点（agent-v1.md 第 3.4、28.1 节）：调用另一个发布过的智能体，按它当前版本的输入输出
 * 填 inputs、output_fields（output_fields 就是这个节点的输出）。后端是 app/agent/dsl/nodes/subflow.py；
 * 默认配置同共用样例 default-configs.json（还没选目标）。支持错误策略，能放进容器。
 */
export const subflowSpec = defineNodeSpec({
  type: 'subflow',
  milestone: 'M2.4',
  icon: Files,
  idPrefix: 'sub',
  kinds: ['chat', 'task'],
  allowInContainer: true,
  supportsErrorPolicy: true,
  defaultConfig: () => emptySubflowConfig(),
  outlets: (config) => handlesOf('subflow', config).map((id) => ({ id })),
  outputs: (config, ctx) => outputsOf('subflow', config, ctx.kind),
  card: SubflowCard,
  panel: SubflowPanel,
});

registerNode(subflowSpec);
