import { ChatLineSquare } from '@element-plus/icons-vue';
import { handlesOf, outputsOf } from '../../dsl/nodeIo';
import { registerNode } from '../registry';
import { defineNodeSpec } from '../spec';
import { defaultLlmConfig } from './defaults';
import LlmCard from './LlmCard.vue';
import LlmPanel from './LlmPanel.vue';

/**
 * 大模型节点（agent-v1.md 第 3.2 节）：调一次模型，输出 text；输出格式为 JSON 时每个字段再有一个同名输出。
 * 后端是 app/agent/dsl/nodes/llm.py；默认配置见 defaults.ts。
 */
export const llmSpec = defineNodeSpec({
  type: 'llm',
  milestone: 'M2.2',
  icon: ChatLineSquare,
  idPrefix: 'llm',
  kinds: ['chat', 'task'],
  allowInContainer: true,
  supportsErrorPolicy: true,
  defaultConfig: defaultLlmConfig,
  outlets: (config) => handlesOf('llm', config).map((id) => ({ id })),
  outputs: (config, ctx) => outputsOf('llm', config, ctx.kind),
  card: LlmCard,
  panel: LlmPanel,
});

registerNode(llmSpec);
