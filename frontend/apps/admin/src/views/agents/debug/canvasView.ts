import type { NodeRunState, RunState } from '@agent-platform/chat-ui';
import type { DebugMode, DebugRunListItem, RunStepOut } from '@/api/agentRuns';
import type {
  CanvasNodeRound,
  CanvasNodeRun,
  CanvasNodeStatus,
  CanvasRunView,
} from '@/workflow/canvas/runBridge';
import type { Graph } from '@/workflow/dsl/types';
import type { DebugTurn } from './useDebugSession';

/**
 * 画布上显示的运行（admin-agent-v1.md 第 5.3 节「画布」一列、5.6、5.8 节）：把调试面板正在看的运行
 * 转成桥上的 CanvasRunView。纯函数；拉步骤、基准，写进桥在 useCanvasView.ts。
 * - 当前会话的运行（流式中的、刚结束的）用事件归并出的 RunState.nodes；
 * - 历史里点开的运行按 GET /runs/{id}/steps 画，它的事件流里有的节点以事件流为准（还在跑的接着更新）；
 * - 容器里的节点（M2.4）带上显示的那一轮：有一轮还在跑就是运行中，都结束了取最后结束的一轮；
 *   步骤里没有总数，按步骤画的只有序号；
 * - from_node：这次没跑、也不在选中节点下游的节点，在基准链上有结果（成功或跳过）的记为 reused。
 *   下游的节点这次会重跑，还没轮到时不显示沿用。基准本身也可以是 from_node 的运行，它沿用的节点
 *   没有步骤行，要顺着 base_run_id 往前找（agent-v1.md 25.6）。
 */

/** 基准链最多往前找几层：超出的更早的运行不再找，那里的节点不标沿用 */
export const MAX_BASE_CHAIN = 10;

/** 调试面板正在看的一次运行 */
export interface ViewSource {
  readonly runId: string;
  readonly mode: DebugMode;
  /** single_node、from_node 选中的节点 */
  readonly nodeId: string | null;
  /** from_node 的基准运行 */
  readonly baseRunId: string | null;
  /** 事件归并出的状态；历史运行还没订阅上时为 null */
  readonly state: RunState | null;
  /** 历史里点开的运行：另按步骤画 */
  readonly fromSteps: boolean;
}

/** 历史里点开的一次运行，和它的事件流归并出的状态 */
export interface HistoryView {
  readonly item: DebugRunListItem;
  readonly state: RunState | null;
}

/** 按运行 id 取拉到的数据；还没拉到时为 undefined */
export interface RunLookups {
  /** GET /runs/{id}/steps */
  steps(runId: string): readonly RunStepOut[] | undefined;
  /** GET /runs/{id} 的 base_run_id；没有基准时为 null */
  baseOf(runId: string): string | null | undefined;
}

// 桥上的约定：还在跑、沿用、跳过时没有耗时
const NO_ELAPSED: ReadonlySet<CanvasNodeStatus> = new Set(['running', 'skipped', 'reused']);
// 基准运行里算「有结果」的步骤（agent-v1.md 第 17 节）
const REUSABLE: ReadonlySet<CanvasNodeStatus> = new Set(['succeeded', 'skipped']);

function entry(
  status: CanvasNodeStatus,
  elapsedMs: number | null | undefined,
  errorCode: string | null | undefined,
): CanvasNodeRun {
  return {
    status,
    elapsedMs: NO_ELAPSED.has(status) ? null : (elapsedMs ?? null),
    errorCode: errorCode ?? null,
  };
}

/** 当前会话里的一次运行 */
export function turnSource(turn: DebugTurn | null | undefined): ViewSource | null {
  if (!turn) {
    return null;
  }
  const { request } = turn;
  return {
    runId: turn.runId,
    mode: request.mode,
    nodeId: request.mode === 'full' ? null : request.nodeId,
    baseRunId: request.mode === 'from_node' ? request.baseRunId : null,
    state: turn.state,
    fromSteps: false,
  };
}

/** 历史里点开的运行：方式、节点和基准运行取列表项 */
export function historySource(view: HistoryView): ViewSource {
  const { item } = view;
  return {
    runId: item.id,
    mode: item.mode,
    nodeId: item.node_id,
    baseRunId: item.base_run_id,
    state: view.state,
    fromSteps: true,
  };
}

/** 容器里的节点才有轮次 */
function withRound(run: CanvasNodeRun, round: CanvasNodeRound | null | undefined): CanvasNodeRun {
  return round ? { ...run, round: { index: round.index, total: round.total } } : run;
}

/** 一个节点的状态；只在有调用时带上：归并没改调用时数组不变，sameView 按引用比较 */
function nodeEntry(node: NodeRunState): CanvasNodeRun {
  const base = withRound(entry(node.status, node.elapsedMs, node.error?.code), node.round);
  return node.toolCalls.length > 0 ? { ...base, toolCalls: node.toolCalls } : base;
}

/** 事件流归并出的节点状态；run.error 指出的节点标成失败（第 5.3 节：出错的节点标红） */
export function nodesFromState(state: RunState): Map<string, CanvasNodeRun> {
  const nodes = new Map<string, CanvasNodeRun>();
  for (const [nodeId, node] of Object.entries(state.nodes)) {
    nodes.set(nodeId, nodeEntry(node));
  }
  const failedAt = state.error?.nodeId;
  const known = failedAt ? nodes.get(failedAt) : undefined;
  if (failedAt && known?.status !== 'failed') {
    nodes.set(failedAt, entry('failed', known?.elapsedMs, state.error?.code));
  }
  return nodes;
}

/** 结束的时间；还没结束的按开始的时间 */
function endedAt(step: RunStepOut): number {
  return Date.parse(step.ended_at ?? step.started_at);
}

/**
 * 一个节点显示哪一步（接口按开始时间排）：有一步还在跑时取最后开始的那一步，都结束了取最后结束的，
 * 同时结束的取排在后面的。容器里并行的几轮各是一步；重试、恢复是同一步
 */
function shownStep(steps: readonly RunStepOut[]): RunStepOut | undefined {
  const running = steps.filter((step) => step.status === 'running');
  if (running.length > 0) {
    return running.at(-1);
  }
  return steps.reduce<RunStepOut | undefined>(
    (shown, step) => (shown && endedAt(shown) > endedAt(step) ? shown : step),
    undefined,
  );
}

function stepEntry(step: RunStepOut): CanvasNodeRun {
  const index = step.iteration_index;
  const round = index === null ? null : { index, total: null };
  return withRound(entry(step.status, step.elapsed_ms, step.error?.code), round);
}

/** 步骤表里的节点状态：同一节点的几步按 shownStep 取一步 */
export function nodesFromSteps(steps: readonly RunStepOut[]): Map<string, CanvasNodeRun> {
  const byNode = new Map<string, RunStepOut[]>();
  for (const step of steps) {
    byNode.set(step.node_id, [...(byNode.get(step.node_id) ?? []), step]);
  }
  const nodes = new Map<string, CanvasNodeRun>();
  byNode.forEach((list, nodeId) => {
    const step = shownStep(list);
    if (step) {
      nodes.set(nodeId, stepEntry(step));
    }
  });
  return nodes;
}

/** 选中节点和它的全部下游：沿连线往后，容器连同里面的节点 */
export function downstreamOf(graph: Graph | null | undefined, nodeId: string): Set<string> {
  const next = new Map<string, string[]>();
  const link = (from: string, to: string): void => {
    const targets = next.get(from);
    if (targets) {
      targets.push(to);
    } else {
      next.set(from, [to]);
    }
  };
  (graph?.edges ?? []).forEach((edge) => link(edge.source, edge.target));
  (graph?.nodes ?? []).forEach((node) => node.parent_id && link(node.parent_id, node.id));

  const reached = new Set([nodeId]);
  const queue = [nodeId];
  for (let id = queue.shift(); id !== undefined; id = queue.shift()) {
    const fresh = (next.get(id) ?? []).filter((target) => !reached.has(target));
    fresh.forEach((target) => reached.add(target));
    queue.push(...fresh);
  }
  return reached;
}

/**
 * from_node 的基准链：first 是这次的基准，往前依次是基准的基准。到没有基准、还没拉到、
 * 成环或满 MAX_BASE_CHAIN 层为止。
 */
export function baseChain(first: string, baseOf: RunLookups['baseOf']): string[] {
  const chain = [first];
  let next = baseOf(first);
  while (next && chain.length < MAX_BASE_CHAIN && !chain.includes(next)) {
    chain.push(next);
    next = baseOf(next);
  }
  return chain;
}

/**
 * 加上沿用的节点：沿基准链从近到远，每个节点看最近一个有它步骤的运行（最后一步），成功或跳过、
 * 这次没跑、也不会重跑的记为 reused，sourceRunId 是那次运行。某一层的步骤还没拉到时停在那里，
 * 免得更早的结果先画出来又被换掉。
 */
function addReused(
  nodes: Map<string, CanvasNodeRun>,
  chain: readonly string[],
  steps: RunLookups['steps'],
  rerun: ReadonlySet<string>,
): void {
  const seen = new Set<string>();
  for (const runId of chain) {
    const layer = steps(runId);
    if (!layer) {
      return;
    }
    nodesFromSteps(layer).forEach((node, nodeId) => {
      const reusable = !seen.has(nodeId) && REUSABLE.has(node.status) && !rerun.has(nodeId);
      seen.add(nodeId);
      if (reusable && !nodes.has(nodeId)) {
        nodes.set(nodeId, {
          status: 'reused',
          elapsedMs: null,
          errorCode: null,
          sourceRunId: runId,
        });
      }
    });
  }
}

/** 画布显示的运行；graph 是当前草稿，用来算 from_node 选中节点的下游 */
export function buildCanvasView(
  source: ViewSource,
  lookups: RunLookups,
  graph: Graph | null | undefined,
): CanvasRunView {
  const nodes = source.fromSteps
    ? nodesFromSteps(lookups.steps(source.runId) ?? [])
    : new Map<string, CanvasNodeRun>();
  if (source.state) {
    nodesFromState(source.state).forEach((node, nodeId) => nodes.set(nodeId, node));
  }
  const baseRunId = source.mode === 'from_node' ? source.baseRunId : null;
  if (baseRunId && source.nodeId) {
    const chain = baseChain(baseRunId, lookups.baseOf);
    addReused(nodes, chain, lookups.steps, downstreamOf(graph, source.nodeId));
  }
  return { runId: source.runId, baseRunId, nodes };
}

function sameRound(a: CanvasNodeRound | undefined, b: CanvasNodeRound | undefined): boolean {
  return a?.index === b?.index && a?.total === b?.total;
}

function sameNode(a: CanvasNodeRun | undefined, b: CanvasNodeRun): boolean {
  return (
    a !== undefined &&
    a.status === b.status &&
    a.elapsedMs === b.elapsedMs &&
    a.errorCode === b.errorCode &&
    a.sourceRunId === b.sourceRunId &&
    a.toolCalls === b.toolCalls &&
    sameRound(a.round, b.round)
  );
}

/** 两次的内容一样：流式时大部分事件（delta）不改节点，不用让画布重画 */
export function sameView(a: CanvasRunView | null, b: CanvasRunView | null): boolean {
  if (a === null || b === null) {
    return a === b;
  }
  if (a.runId !== b.runId || a.baseRunId !== b.baseRunId || a.nodes.size !== b.nodes.size) {
    return false;
  }
  return [...b.nodes].every(([nodeId, node]) => sameNode(a.nodes.get(nodeId), node));
}
