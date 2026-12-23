import { configOp } from '@/workflow/controls/fieldPath';
import type { GraphOp } from '@/workflow/dsl/graph';
import { SKILL_HARNESS } from '@/workflow/dsl/nodeIo';
import type { Graph, NodeConfigOf, NodeOf } from '@/workflow/dsl/types';

/**
 * 简单形状（agent-v1.md 2.9）里表单要的东西：start → agent → answer / end，智能体节点的 id 固定为 agent。
 * 回复、结束节点在简单形状里是固定的，表单不碰。
 * 知识库、「没检索到时」、技能的操作按节点 id 改：画布上智能体节点的面板也用这几段（id 不一定是 agent），
 * 不给 nodeId 时是简单形状里的 agent。
 */

export const AGENT_NODE_ID = 'agent';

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
  nodeId: string = AGENT_NODE_ID,
): GraphOp {
  if (kbIds.length === 0) {
    return configOp(nodeId, ['knowledge'], null);
  }
  if (knowledge) {
    return configOp(nodeId, ['knowledge', 'kb_ids'], kbIds);
  }
  return configOp(nodeId, ['knowledge'], newKnowledge(kbIds));
}

/**
 * 换「没检索到时」：no_hit_policy 是按 mode 区分的联合，allow_model 不能带 text（后端 extra=forbid），
 * 所以整个替换；换回固定回复时用 text 恢复之前写的。
 */
export function noHitPolicyOp(
  mode: NoHitMode,
  text: string,
  nodeId: string = AGENT_NODE_ID,
): GraphOp {
  const policy: NoHitPolicy = mode === 'fixed_reply' ? { mode, text } : { mode };
  return configOp(nodeId, ['knowledge', 'no_hit_policy'], policy);
}

export function noHitTextOf(policy: NoHitPolicy | undefined): string {
  return policy?.mode === 'fixed_reply' ? (policy.text ?? '') : '';
}

/**
 * 勾选的技能变了（store-v1.md 10.3）：有技能而运行框架还不能带技能时，同一步换成 agent-loop/2，撤销一次一起还原。
 * 去掉最后一个时不换回去：没有技能时两个版本的行为一样，换回去会让引用了 files 输出的下游出问题。
 */
export function skillBindingsOp(
  config: Pick<AgentConfig, 'harness'>,
  ids: string[],
  nodeId: string = AGENT_NODE_ID,
): GraphOp {
  const switching = ids.length > 0 && config.harness !== SKILL_HARNESS;
  const also = switching ? [{ path: ['harness'], value: SKILL_HARNESS }] : undefined;
  return configOp(nodeId, ['skill_binding_ids'], ids, also);
}
