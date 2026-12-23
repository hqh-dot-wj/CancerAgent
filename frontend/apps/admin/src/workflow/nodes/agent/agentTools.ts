import type { ModelCapability } from '@/api/modelHub';
import { uniqueFieldName } from '../../controls/fieldDecl';
import type { NodeConfigOf } from '../../dsl/types';

/**
 * 智能体工具（agent-v1.md 第 28.4 节，后端 app/agent/dsl/nodes/agent.py、validation/call_sites.py）：
 * 智能体节点把别的智能体当成一个函数给模型调。
 * - 最多 10 个；函数名 ^[a-z][a-z0-9_]{0,31}$、不含 __（工具的函数名都带 __），同一节点里不重复；
 *   同一个目标在一个节点里只能出现一次。格式、重名由校验报（FIELD_INVALID、NAME_DUPLICATE），输入时按掩码收窄；
 * - 说明最多 500 个字符，为空时用目标的说明，说明也为空时用名称；
 * - 有工具、技能或智能体工具时，模型要能调用工具（tool_call）。
 * 纯函数，不依赖 Vue。
 */

export type AgentToolsConfig = Pick<
  NodeConfigOf<'agent'>,
  'tool_binding_ids' | 'skill_binding_ids' | 'agent_tools'
>;
export type AgentToolItem = NonNullable<NodeConfigOf<'agent'>['agent_tools']>[number];

/** 同后端 AGENT_TOOLS_MAX、AGENT_TOOL_DESCRIPTION_MAX_LENGTH，函数名同 FUNCTION_NAME_RE */
export const AGENT_TOOLS_MAX = 10;
export const FUNCTION_NAME_MAX_LENGTH = 32;
export const AGENT_TOOL_DESCRIPTION_MAX_LENGTH = 500;

const NAME_PREFIX = 'agent';

/** 函数名的掩码：小写字母、数字、下划线，字母开头，连续的下划线并成一个，最多 32 个字符 */
export function maskFunctionName(raw: string): string {
  return raw
    .toLowerCase()
    .replace(/[^a-z0-9_]/g, '')
    .replace(/^[^a-z]+/, '')
    .replace(/_{2,}/g, '_')
    .slice(0, FUNCTION_NAME_MAX_LENGTH);
}

/** 新加的一个：还没选目标，函数名取 agent_N 里没用过的 */
export function newAgentTool(tools: readonly AgentToolItem[]): AgentToolItem {
  return { agent_id: '', name: uniqueFieldName(NAME_PREFIX, tools), description: '' };
}

/** 模型要的能力：有工具、技能或智能体工具时要能调用工具，这几样都是当函数交给模型的 */
export function agentModelCapability(
  config: AgentToolsConfig | null | undefined,
): ModelCapability | undefined {
  const lists = [config?.tool_binding_ids, config?.skill_binding_ids, config?.agent_tools];
  return lists.some((items) => (items?.length ?? 0) > 0) ? 'tool_call' : undefined;
}
