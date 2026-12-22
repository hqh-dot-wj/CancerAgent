import { emptyModelSelection } from '../../controls/modelChoices';
import type { NodeConfigOf } from '../../dsl/types';

/**
 * 智能体节点的默认配置：同共用样例 default-configs.json（配置模型什么都不填时的值），和智能体类型无关。
 * 新建节点用它；草稿里的节点缺了 config 时面板按它显示（同后端的默认值）。
 * 新建智能体时的用户消息、历史轮数由后端 default_graph 给，不在这里。
 */

const HARNESS = 'agent-loop/1';
const MAX_STEPS = 8;
const MAX_TOOL_CALLS = 10;
const MAX_OUTPUT_TOKENS = 2000;

/** 模型留空，发布前要选 */
export function defaultAgentConfig(): NodeConfigOf<'agent'> {
  return {
    harness: HARNESS,
    model: emptyModelSelection(),
    fallback_models: [],
    system_prompt: '',
    query: '',
    context: null,
    knowledge: null,
    tool_binding_ids: [],
    agent_tools: [],
    history_turns: 0,
    limits: {
      max_steps: MAX_STEPS,
      max_tool_calls: MAX_TOOL_CALLS,
      max_output_tokens: MAX_OUTPUT_TOKENS,
    },
  };
}
