import { RefreshRight } from '@element-plus/icons-vue';
import { handlesOf, outputsOf } from '../../dsl/nodeIo';
import { registerNode } from '../registry';
import { defineNodeSpec } from '../spec';
import { defaultLoopConfig } from './loop';
import LoopCard from './LoopCard.vue';
import LoopPanel from './LoopPanel.vue';

/**
 * 循环（agent-v1.md 第 3.4、28.1 节）：重复跑容器里的节点，每轮跑完先更新循环变量、再判断结束条件，
 * 最多 max_iterations 轮。后端是 app/agent/dsl/nodes/loop.py；默认配置同共用样例 default-configs.json。
 * 是容器：出口 body（连向容器里的第一个节点）、out；输出是各循环变量的最终值和 iterations（跑了几轮）。
 * 不能放进另一个容器，不支持错误策略。
 */
export const loopSpec = defineNodeSpec({
  type: 'loop',
  milestone: 'M2.4',
  icon: RefreshRight,
  idPrefix: 'loop',
  kinds: ['chat', 'task'],
  container: true,
  allowInContainer: false,
  supportsErrorPolicy: false,
  defaultConfig: defaultLoopConfig,
  outlets: (config) => handlesOf('loop', config).map((id) => ({ id })),
  outputs: (config, ctx) => outputsOf('loop', config, ctx.kind),
  card: LoopCard,
  panel: LoopPanel,
});

registerNode(loopSpec);
