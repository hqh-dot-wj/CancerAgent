import { Connection } from '@element-plus/icons-vue';
import { handlesOf, outputsOf } from '../../dsl/nodeIo';
import { registerNode } from '../registry';
import { defineNodeSpec } from '../spec';
import AggregatorCard from './AggregatorCard.vue';
import AggregatorPanel from './AggregatorPanel.vue';
import { defaultGroup } from './groups';

/**
 * 聚合节点（agent-v1.md 第 3.4、28.1 节）：把几条分支上的同类型变量合成一个，每组一个同名输出，
 * 类型跟着引用走（nodeOutputs 记 null，推导见 dsl/nodeIo.ts 的 derivedOutputs）。
 * 后端是 app/agent/dsl/nodes/aggregator.py；默认配置同共用样例 default-configs.json（一组 output）。
 * 不支持错误策略，能放进容器。
 */
export const aggregatorSpec = defineNodeSpec({
  type: 'aggregator',
  milestone: 'M2.4',
  icon: Connection,
  idPrefix: 'agg',
  kinds: ['chat', 'task'],
  allowInContainer: true,
  supportsErrorPolicy: false,
  defaultConfig: () => ({ groups: [defaultGroup()] }),
  outlets: (config) => handlesOf('aggregator', config).map((id) => ({ id })),
  outputs: (config, ctx) => outputsOf('aggregator', config, ctx.kind),
  card: AggregatorCard,
  panel: AggregatorPanel,
});

registerNode(aggregatorSpec);
