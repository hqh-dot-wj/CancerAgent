import { endedNode, startedNode, stopCalls } from './toolCalls';
import type { NodeRoundState, NodeRunState, RunEventName, RunEventPayload } from './types';

/**
 * 容器里的节点每轮的状态（admin-agent-v1.md 第 19 节「运行状态」，M2.4）：每轮一个步骤，
 * node.start、node.end 带 iteration_index、iteration_total、parent_step_id。
 * - 并行迭代时几轮同时在跑：有一轮还在跑，节点就是运行中，显示最近开始的那一轮；
 * - 都结束了，按最后结束的那一轮显示（状态、耗时、错误、序号都取它）；
 * - 容器换了一个步骤（parent_step_id 变了）时，从头记还在跑的轮。
 * 主图上的节点不带轮次，照 toolCalls.ts 的 startedNode、endedNode。
 */

type EventData<E extends RunEventName> = Extract<RunEventPayload, { event: E }>['data'];
type NodeStartData = EventData<'node.start'>;
type NodeEndData = EventData<'node.end'>;

const NO_STEPS: readonly string[] = [];

/** 同一次容器执行里还在跑的轮 */
function runningOf(prev: NodeRunState | undefined, parentStepId: string | null): readonly string[] {
  const round = prev?.round;
  return round && round.parentStepId === parentStepId ? round.running : NO_STEPS;
}

function roundOf(
  data: NodeStartData | NodeEndData,
  index: number,
  running: readonly string[],
): NodeRoundState {
  return {
    index,
    total: data.iteration_total ?? null,
    parentStepId: data.parent_step_id ?? null,
    running,
  };
}

/** node.start：这一轮记为在跑（重试时同一个步骤再发一次，不重复记） */
export function startedRound(prev: NodeRunState | undefined, data: NodeStartData): NodeRunState {
  const node = startedNode(prev, data);
  const index = data.iteration_index;
  if (index === undefined || index === null) {
    return node;
  }
  const running = runningOf(prev, data.parent_step_id ?? null);
  const next = running.includes(data.step_id) ? running : [...running, data.step_id];
  return { ...node, round: roundOf(data, index, next) };
}

/** node.end：别的轮还在跑时节点仍是运行中，只收掉这一步的工具调用；都结束了取这一轮 */
export function endedRound(prev: NodeRunState | undefined, data: NodeEndData): NodeRunState {
  const ended = endedNode(prev, data);
  const index = data.iteration_index;
  if (index === undefined || index === null) {
    return ended;
  }
  const running = runningOf(prev, data.parent_step_id ?? null).filter(
    (stepId) => stepId !== data.step_id,
  );
  if (prev?.round && running.length > 0) {
    const toolCalls = prev.stepId === data.step_id ? ended.toolCalls : prev.toolCalls;
    return { ...prev, toolCalls, round: { ...prev.round, running } };
  }
  return { ...ended, round: roundOf(data, index, NO_STEPS) };
}

/** 运行结束时还在跑、停着的节点：改成已停止，没有结果的工具调用和还在跑的轮一并停下 */
export function stoppedNode(node: NodeRunState): NodeRunState {
  const stopped: NodeRunState = {
    ...node,
    status: 'cancelled',
    toolCalls: stopCalls(node.toolCalls),
  };
  return node.round ? { ...stopped, round: { ...node.round, running: NO_STEPS } } : stopped;
}
