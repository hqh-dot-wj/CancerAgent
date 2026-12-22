import { MagicStick } from '@element-plus/icons-vue';
import { HANDLE_OUT, outputsOf } from '../../dsl/nodeIo';
import type { NodeConfigOf } from '../../dsl/types';
import { registerNode } from '../registry';
import { defineNodeSpec } from '../spec';
import AgentCard from './AgentCard.vue';
import AgentPanel from './AgentPanel.vue';

/**
 * 智能体节点（agent-v1.md 第 3.2、15 节）：运行框架 agent-loop/1，输出 text、citations。
 * 后端是 app/agent/dsl/nodes/agent.py；默认配置同共用样例 default-configs.json（配置模型什么都不填时的值），
 * 和智能体类型无关。新建智能体时的用户消息、历史轮数由后端 default_graph 给，不在这里。
 */

const HARNESS = 'agent-loop/1';
const MAX_STEPS = 8;
const MAX_TOOL_CALLS = 10;
const MAX_OUTPUT_TOKENS = 2000;

/** 模型留空，发布前要选 */
function defaultConfig(): NodeConfigOf<'agent'> {
  return {
    harness: HARNESS,
    model: {
      model_or_route: null,
      params: { temperature: null, top_p: null, reasoning_effort: null },
    },
    fallback_models: [],
    system_prompt: '',
    query: '',
    context: null,
    knowledge: null,
    tool_binding_ids: [],
    history_turns: 0,
    limits: {
      max_steps: MAX_STEPS,
      max_tool_calls: MAX_TOOL_CALLS,
      max_output_tokens: MAX_OUTPUT_TOKENS,
    },
  };
}

export const agentSpec = defineNodeSpec({
  type: 'agent',
  milestone: 'M2.1',
  icon: MagicStick,
  idPrefix: 'agent',
  kinds: ['chat', 'task'],
  allowInContainer: true,
  supportsErrorPolicy: true,
  defaultConfig,
  outlets: () => [{ id: HANDLE_OUT }],
  outputs: (config, ctx) => outputsOf('agent', config, ctx.kind),
  card: AgentCard,
  panel: AgentPanel,
});

registerNode(agentSpec);
