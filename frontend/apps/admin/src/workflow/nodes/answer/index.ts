import { ChatDotRound } from '@element-plus/icons-vue';
import { handlesOf, outputsOf } from '../../dsl/nodeIo';
import { registerNode } from '../registry';
import { defineNodeSpec } from '../spec';
import AnswerCard from './AnswerCard.vue';
import AnswerPanel from './AnswerPanel.vue';

/**
 * 回复节点（agent-v1.md 第 3.2、14.6 节）：只有对话型能用，可以有多个，没有输出。
 * 后端是 app/agent/dsl/nodes/answer.py；默认配置同共用样例 default-configs.json。
 */
export const answerSpec = defineNodeSpec({
  type: 'answer',
  milestone: 'M2.1',
  icon: ChatDotRound,
  idPrefix: 'answer',
  kinds: ['chat'],
  allowInContainer: false,
  supportsErrorPolicy: false,
  defaultConfig: () => ({ text: '' }),
  outlets: (config) => handlesOf('answer', config).map((id) => ({ id })),
  outputs: (config, ctx) => outputsOf('answer', config, ctx.kind),
  card: AnswerCard,
  panel: AnswerPanel,
});

registerNode(answerSpec);
