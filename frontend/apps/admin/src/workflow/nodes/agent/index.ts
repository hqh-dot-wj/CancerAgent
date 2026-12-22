import { MagicStick } from '@element-plus/icons-vue';
import { handlesOf, outputsOf } from '../../dsl/nodeIo';
import { registerNode } from '../registry';
import { defineNodeSpec } from '../spec';
import AgentCard from './AgentCard.vue';
import AgentPanel from './AgentPanel.vue';
import { defaultAgentConfig } from './defaults';

/**
 * 智能体节点（agent-v1.md 第 3.2、15 节）：运行框架 agent-loop/1，输出 text、citations。
 * 后端是 app/agent/dsl/nodes/agent.py；默认配置见 defaults.ts。
 */
export const agentSpec = defineNodeSpec({
  type: 'agent',
  milestone: 'M2.1',
  icon: MagicStick,
  idPrefix: 'agent',
  kinds: ['chat', 'task'],
  allowInContainer: true,
  supportsErrorPolicy: true,
  defaultConfig: defaultAgentConfig,
  outlets: (config) => handlesOf('agent', config).map((id) => ({ id })),
  outputs: (config, ctx) => outputsOf('agent', config, ctx.kind),
  card: AgentCard,
  panel: AgentPanel,
});

registerNode(agentSpec);
