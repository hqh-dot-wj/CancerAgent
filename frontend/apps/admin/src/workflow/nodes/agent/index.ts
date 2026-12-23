import { MagicStick } from '@element-plus/icons-vue';
import { handlesOf, outputsOf } from '../../dsl/nodeIo';
import { registerNode } from '../registry';
import { defineNodeSpec } from '../spec';
import AgentCard from './AgentCard.vue';
import AgentPanel from './AgentPanel.vue';
import { defaultAgentConfig, newAgentConfig } from './defaults';

/**
 * 智能体节点（agent-v1.md 第 3.2、15 节）：输出 text、citations，运行框架是 agent-loop/2（能带技能，
 * store-v1.md 10.3）时另有 files。后端是 app/agent/dsl/nodes/agent.py；默认配置见 defaults.ts。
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
  newConfig: newAgentConfig,
  outlets: (config) => handlesOf('agent', config).map((id) => ({ id })),
  outputs: (config, ctx) => outputsOf('agent', config, ctx.kind),
  card: AgentCard,
  panel: AgentPanel,
});

registerNode(agentSpec);
