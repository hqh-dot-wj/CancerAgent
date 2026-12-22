import type { SseEvent } from '../sse/stream';
import { addPending, endPending, resumed } from './pending';
import { endedRound, startedRound, stoppedNode } from './rounds';
import { recordCall, recordResult } from './toolCalls';
import type {
  AnswerSegment,
  Citation,
  NodeRunState,
  RunEventName,
  RunEventPayload,
  RunState,
} from './types';

export { dismissPending, replacePending } from './pending';

/**
 * 事件归并（admin-agent-v1.md 第 5.3 节）：纯函数，把一条事件并进运行状态。
 * 一次运行用一份 initialRunState()：不同运行的事件 id 可能相同，混用会被当成重复丢掉。
 * 待处理项见 pending.ts，工具调用见 toolCalls.ts，容器里的节点每轮的状态见 rounds.ts。
 */

/** 事件名对应的 data，取自生成的 RunEvent 联合 */
type EventData<E extends RunEventName> = Extract<RunEventPayload, { event: E }>['data'];
type Handlers = {
  readonly [E in RunEventName]: (state: RunState, data: EventData<E>) => RunState;
};

const TERMINAL_EVENTS: ReadonlySet<string> = new Set<RunEventName>(['run.end', 'run.error']);
/** 这几种以外的事件到了，说明停着的运行已经恢复（暂停时引擎不再发别的事件，见 pending.ts） */
const HOLDING_EVENTS: ReadonlySet<RunEventName> = new Set<RunEventName>([
  'tool.confirm_required',
  'human_input.required',
  'run.end',
  'run.error',
]);

export function initialRunState(): RunState {
  return {
    status: 'queued',
    runId: null,
    nodes: {},
    segments: [],
    answer: null,
    outputs: null,
    citations: [],
    pending: [],
    seenItems: new Set<string>(),
    handledItems: new Set<string>(),
    serverItems: null,
    usage: null,
    elapsedMs: null,
    error: null,
    seenIds: new Set<string>(),
    lastEventId: null,
  };
}

function withNode(state: RunState, nodeId: string, node: NodeRunState): RunState {
  return { ...state, nodes: { ...state.nodes, [nodeId]: node } };
}

/** 回复节点按第一次出现的顺序分段，同一节点的文本接在自己那段后面 */
function appendDelta(
  segments: readonly AnswerSegment[],
  nodeId: string,
  text: string,
): readonly AnswerSegment[] {
  const index = segments.findIndex((segment) => segment.nodeId === nodeId);
  if (index === -1) return [...segments, { nodeId, text }];
  return segments.map((segment, at) =>
    at === index ? { nodeId, text: segment.text + text } : segment,
  );
}

function mergeCitations(
  known: readonly Citation[],
  incoming: readonly Citation[],
): readonly Citation[] {
  const seen = new Set(known.map((citation) => citation.paragraph_id));
  const added = incoming.filter((citation) => {
    if (seen.has(citation.paragraph_id)) return false;
    seen.add(citation.paragraph_id);
    return true;
  });
  return added.length === 0 ? known : [...known, ...added];
}

/**
 * 后端取消节点时不发 node.end：运行结束时还在 running、paused 的节点改成 cancelled，
 * 它们还没有结果的工具调用、还在跑的轮一起改；已有结果的节点不动
 */
function cancelRunning(nodes: RunState['nodes']): RunState['nodes'] {
  let next: Record<string, NodeRunState> | null = null;
  for (const [nodeId, node] of Object.entries(nodes)) {
    if (node.status !== 'running' && node.status !== 'paused') continue;
    next ??= { ...nodes };
    next[nodeId] = stoppedNode(node);
  }
  return next ?? nodes;
}

const HANDLERS: Handlers = {
  // 还没开始时进入运行中；停着的运行由 resumed 决定（恢复时也可能再发一次）
  'run.start': (state, data) => ({
    ...state,
    status: state.status === 'queued' ? 'running' : state.status,
    runId: data.run_id,
  }),
  'node.start': (state, data) =>
    withNode(state, data.node_id, startedRound(state.nodes[data.node_id], data)),
  // 跳过的节点只有 node.end
  'node.end': (state, data) =>
    withNode(state, data.node_id, endedRound(state.nodes[data.node_id], data)),
  'retrieval.done': (state, data) => ({
    ...state,
    citations: mergeCitations(state.citations, data.citations),
  }),
  delta: (state, data) => ({
    ...state,
    segments: appendDelta(state.segments, data.node_id, data.text),
  }),
  'tool.call': recordCall,
  'tool.result': recordResult,
  'tool.confirm_required': addPending,
  'human_input.required': addPending,
  // 分段原样保留：收到过 delta 时按分段显示，没收到过（流已过期，只有合成的终止事件）时用 answer
  'run.end': (state, data) => ({
    ...endPending(state),
    status: data.status,
    nodes: cancelRunning(state.nodes),
    answer: data.answer ?? null,
    outputs: data.outputs ?? null,
    usage: data.usage ?? null,
    elapsedMs: data.elapsed_ms ?? null,
  }),
  'run.error': (state, data) => ({
    ...endPending(state),
    status: data.status,
    nodes: cancelRunning(state.nodes),
    error: {
      code: data.code,
      message: data.message,
      retryable: data.retryable,
      nodeId: data.node_id ?? null,
    },
  }),
};

function isRunEventName(type: string): type is RunEventName {
  return Object.hasOwn(HANDLERS, type);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** data 不是 JSON 对象、字段对不上时返回 null，由调用方原样返回旧状态 */
function reduce(state: RunState, type: RunEventName, raw: string): RunState | null {
  const handler = HANDLERS[type] as (state: RunState, data: unknown) => RunState;
  try {
    const data: unknown = JSON.parse(raw);
    if (!isRecord(data)) return null;
    return handler(HOLDING_EVENTS.has(type) ? state : resumed(state), data);
  } catch {
    return null;
  }
}

/**
 * 纯函数：把一条事件并进状态，返回新状态。按事件 id 去重，重放、乱序补发、重复的结果和只收一次相同；
 * 不认识的事件、解析不了的 data 原样返回。
 */
export function applyRunEvent(state: RunState, event: SseEvent): RunState {
  const { id, type } = event;
  if (id !== '' && state.seenIds.has(id)) return state;
  if (!isRunEventName(type)) return state;
  const next = reduce(state, type, event.data);
  if (next === null) return state;
  // 没有 id 的事件没法去重，也不能拿来续传
  if (id === '') return next;
  // 每条复制一次集合：一次运行几千条事件，从头重放也只要几十毫秒
  return { ...next, seenIds: new Set(next.seenIds).add(id), lastEventId: id };
}

/** run.end、run.error：给 openEventStream 的 isTerminal */
export function isTerminalRunEvent(type: string): boolean {
  return TERMINAL_EVENTS.has(type);
}
