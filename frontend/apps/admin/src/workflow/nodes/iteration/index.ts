import { List } from '@element-plus/icons-vue';
import { handlesOf, outputsOf } from '../../dsl/nodeIo';
import { registerNode } from '../registry';
import { defineNodeSpec } from '../spec';
import { defaultIterationConfig } from './iteration';
import IterationCard from './IterationCard.vue';
import IterationPanel from './IterationPanel.vue';

/**
 * 迭代（agent-v1.md 第 3.4、28.1 节）：对列表里的每一项跑一遍容器里的节点，收集每项的一个输出。
 * 后端是 app/agent/dsl/nodes/iteration.py；默认配置同共用样例 default-configs.json。
 * 是容器：出口 body（连向容器里的第一个节点）、out；输出 output 的类型跟着收集的输出走，推导见 dsl/derived.ts。
 * 不能放进另一个容器，不支持错误策略（某项出错时怎么办由 on_item_error 定）。
 */
export const iterationSpec = defineNodeSpec({
  type: 'iteration',
  milestone: 'M2.4',
  icon: List,
  idPrefix: 'iter',
  kinds: ['chat', 'task'],
  container: true,
  allowInContainer: false,
  supportsErrorPolicy: false,
  defaultConfig: defaultIterationConfig,
  outlets: (config) => handlesOf('iteration', config).map((id) => ({ id })),
  outputs: (config, ctx) => outputsOf('iteration', config, ctx.kind),
  card: IterationCard,
  panel: IterationPanel,
});

registerNode(iterationSpec);
