import type {
  NodeRunState,
  RunEventName,
  RunEventPayload,
  RunState,
  SkillCallState,
  ToolCallState,
  ToolCallStatus,
} from './types';

/**
 * 工具调用的归并（admin-agent-v1.md 第 5.3、17 节，M2.3）：tool.call、tool.result 按 call_id 配对，
 * 记到所在节点的 toolCalls 上。配对和先后无关：tool.result 先到也记下，tool.call 后到时补上操作和参数，
 * 已有的结果不会被改回 running。节点暂停时还没有结果的调用在等确认（pending）。
 */

type EventData<E extends RunEventName> = Extract<RunEventPayload, { event: E }>['data'];
type CallData = EventData<'tool.call'>;
type ResultData = EventData<'tool.result'>;
type NodeStartData = EventData<'node.start'>;
type NodeEndData = EventData<'node.end'>;

const NO_CALLS: readonly ToolCallState[] = [];

type Settle = Readonly<Partial<Record<ToolCallStatus, ToolCallStatus>>>;
// 节点暂停：还没有结果的调用在等确认
const ON_PAUSE: Settle = { running: 'pending' };
// 节点结束（不是暂停）、运行结束：在跑的已停止，等确认的不会再执行
const ON_END: Settle = { running: 'cancelled', pending: 'skipped' };

/** 节点还在跑或停着：它的调用还可能有结果 */
function isActive(node: NodeRunState): boolean {
  return node.status === 'running' || node.status === 'paused';
}

/** 同一次执行：步骤 id 一样，或者工具事件先到、还不知道步骤 */
function sameStep(node: NodeRunState | undefined, stepId: string): node is NodeRunState {
  return node !== undefined && (node.stepId === null || node.stepId === stepId);
}

function settle(calls: readonly ToolCallState[], change: Settle): readonly ToolCallState[] {
  if (!calls.some((call) => change[call.status] !== undefined)) {
    return calls;
  }
  return calls.map((call) => {
    const status = change[call.status];
    return status ? { ...call, status } : call;
  });
}

/** 节点结束（不是暂停）、运行结束时还没有结果的调用：在跑的已停止，等确认的未执行 */
export function stopCalls(calls: readonly ToolCallState[]): readonly ToolCallState[] {
  return settle(calls, ON_END);
}

/**
 * node.start：恢复（同一个 step_id，节点停着或还在跑）时保留这一步的工具调用；
 * 重试、循环里的下一轮从头记
 */
export function startedNode(prev: NodeRunState | undefined, data: NodeStartData): NodeRunState {
  const keep = sameStep(prev, data.step_id) && isActive(prev);
  return {
    status: 'running',
    stepId: data.step_id,
    elapsedMs: null,
    tokens: null,
    error: null,
    toolCalls: keep ? prev.toolCalls : NO_CALLS,
  };
}

/** node.end：暂停时还没有结果的调用改成等确认，别的结束方式按 stopCalls 收尾 */
export function endedNode(prev: NodeRunState | undefined, data: NodeEndData): NodeRunState {
  const calls = sameStep(prev, data.step_id) ? prev.toolCalls : NO_CALLS;
  return {
    status: data.status,
    stepId: data.step_id,
    elapsedMs: data.elapsed_ms ?? null,
    tokens: data.tokens ?? null,
    error: data.error ?? null,
    toolCalls: settle(calls, data.status === 'paused' ? ON_PAUSE : ON_END),
  };
}

/** 工具事件比 node.start 先到（乱序）：先记一个还在跑的节点，node.start 到了再补上步骤 */
function nodeOf(state: RunState, nodeId: string): NodeRunState {
  return (
    state.nodes[nodeId] ?? {
      status: 'running',
      stepId: null,
      elapsedMs: null,
      tokens: null,
      error: null,
      toolCalls: NO_CALLS,
    }
  );
}

function withCall(
  state: RunState,
  nodeId: string,
  callId: string,
  merge: (node: NodeRunState, known: ToolCallState | undefined) => ToolCallState,
): RunState {
  const node = nodeOf(state, nodeId);
  const index = node.toolCalls.findIndex((call) => call.callId === callId);
  const next = merge(node, index === -1 ? undefined : node.toolCalls[index]);
  const toolCalls =
    index === -1
      ? [...node.toolCalls, next]
      : node.toolCalls.map((call, at) => (at === index ? next : call));
  return { ...state, nodes: { ...state.nodes, [nodeId]: { ...node, toolCalls } } };
}

/** 新记下的调用：节点在跑时在跑，停着时在等确认，已经结束的不会再有结果 */
function freshStatus(node: NodeRunState): ToolCallStatus {
  if (node.status === 'paused') {
    return 'pending';
  }
  return node.status === 'running' ? 'running' : 'cancelled';
}

type CallPart = Pick<
  ToolCallState,
  'bindingId' | 'operation' | 'agentId' | 'skill' | 'argumentsPreview'
>;
type ResultPart = Pick<ToolCallState, 'status' | 'elapsedMs' | 'resultPreview' | 'childRunId'>;

/** 两个事件都还没到的部分 */
const BLANK: Omit<ToolCallState, 'callId' | 'status'> = {
  bindingId: null,
  operation: null,
  agentId: null,
  childRunId: null,
  skill: null,
  argumentsPreview: null,
  elapsedMs: null,
  resultPreview: null,
};

function skillPart(skill: CallData['skill']): SkillCallState | null {
  return skill
    ? {
        action: skill.action,
        name: skill.name,
        path: skill.path ?? null,
        script: skill.script ?? null,
      }
    : null;
}

/**
 * tool.call 带来的：工具调用有绑定和操作，智能体工具（M2.4）有目标智能体，
 * 技能的调用（store-v1.md 10.2）另带做的是什么
 */
function callPart(data: CallData): CallPart {
  return {
    bindingId: data.binding_id ?? null,
    operation: data.operation ?? null,
    agentId: data.agent_id ?? null,
    skill: skillPart(data.skill),
    argumentsPreview: data.arguments_preview ?? null,
  };
}

/** tool.result 带来的：智能体工具另带子运行 */
function resultPart(data: ResultData): ResultPart {
  return {
    status: data.status,
    elapsedMs: data.elapsed_ms ?? null,
    resultPreview: data.result_preview ?? null,
    childRunId: data.child_run_id ?? null,
  };
}

/** tool.call：开始调用；已经有结果时只补上操作和参数 */
export function recordCall(state: RunState, data: CallData): RunState {
  return withCall(state, data.node_id, data.call_id, (node, known) => ({
    ...BLANK,
    ...known,
    callId: data.call_id,
    status: known?.status ?? freshStatus(node),
    ...callPart(data),
  }));
}

/** tool.result：调用的结果；tool.call 还没到时操作和参数先空着 */
export function recordResult(state: RunState, data: ResultData): RunState {
  return withCall(state, data.node_id, data.call_id, (_node, known) => ({
    ...BLANK,
    ...known,
    callId: data.call_id,
    ...resultPart(data),
  }));
}
