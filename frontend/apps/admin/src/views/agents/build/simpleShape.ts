import type { ConfigPath, GraphOp } from '@/workflow/dsl/graph';
import type { Graph, NodeConfigOf, NodeOf, VarType } from '@/workflow/dsl/types';

/**
 * 简单形状（agent-v1.md 2.9）里表单要的东西：start → agent → answer / end，智能体节点的 id 固定为 agent。
 * 回复、结束节点在简单形状里是固定的，表单不碰。
 */

export const AGENT_NODE_ID = 'agent';

/** 开始节点输入能用的类型、保留名（同后端 app/agent/dsl/nodes/start.py：两种类型都保留 query、files） */
export const START_INPUT_TYPES: readonly VarType[] = [
  'string',
  'number',
  'boolean',
  'array[string]',
];
export const START_RESERVED_NAMES: readonly string[] = ['query', 'files'];
export const START_INPUT_PREFIX = 'input';
/** 开始节点的输入在 config 里的路径 */
export const INPUTS_BASE: ConfigPath = ['inputs'];

/** 表单里的折叠面板（ElCollapseItem 的 name 和 data-collapse）：定位到里面的字段时先展开 */
export const ADVANCED_COLLAPSE = 'advanced';
export const OPTIONS_COLLAPSE = 'retrievalOptions';

export type AgentConfig = NodeConfigOf<'agent'>;
export type AgentKnowledge = NonNullable<AgentConfig['knowledge']>;
export type NoHitPolicy = NonNullable<AgentKnowledge['no_hit_policy']>;
export type NoHitMode = NoHitPolicy['mode'];

export function agentNodeOf(graph: Graph): NodeOf<'agent'> | undefined {
  return graph.nodes?.find(
    (node): node is NodeOf<'agent'> => node.type === 'agent' && node.id === AGENT_NODE_ID,
  );
}

export function startNodeOf(graph: Graph): NodeOf<'start'> | undefined {
  return graph.nodes?.find((node): node is NodeOf<'start'> => node.type === 'start');
}

/** 智能体节点的修改 */
export function agentOp(path: ConfigPath, value: unknown): GraphOp {
  return { type: 'node.config', nodeId: AGENT_NODE_ID, path, value };
}

/** 第一次选知识库时整份建出来，其余项取后端的默认值（app/agent/dsl/nodes/agent.py 的 AgentKnowledge） */
function newKnowledge(kbIds: string[]): AgentKnowledge {
  return {
    kb_ids: kbIds,
    query: '',
    options: { rerank: true },
    no_hit_policy: { mode: 'fixed_reply', text: '' },
  };
}

/** 选的知识库变了：清空时 knowledge 整个置为 null（第 3.3 节），从无到有时整份建出来 */
export function knowledgeBasesOp(
  knowledge: AgentKnowledge | null | undefined,
  kbIds: string[],
): GraphOp {
  if (kbIds.length === 0) {
    return agentOp(['knowledge'], null);
  }
  if (knowledge) {
    return agentOp(['knowledge', 'kb_ids'], kbIds);
  }
  return agentOp(['knowledge'], newKnowledge(kbIds));
}

/**
 * 换「没检索到时」：no_hit_policy 是按 mode 区分的联合，allow_model 不能带 text（后端 extra=forbid），
 * 所以整个替换；换回固定回复时用 text 恢复之前写的。
 */
export function noHitPolicyOp(mode: NoHitMode, text: string): GraphOp {
  const policy: NoHitPolicy = mode === 'fixed_reply' ? { mode, text } : { mode };
  return agentOp(['knowledge', 'no_hit_policy'], policy);
}

export function noHitTextOf(policy: NoHitPolicy | undefined): string {
  return policy?.mode === 'fixed_reply' ? (policy.text ?? '') : '';
}
