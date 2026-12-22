import { applyRunEvent, initialRunState, type RunState } from '@agent-platform/chat-ui';
import { describe, expect, it } from 'vitest';
import { sampleGraph } from '@/testing/draftEditor';
import type { RunStepOut } from '@/api/agentRuns';
import type { CanvasNodeRun } from '@/workflow/canvas/runBridge';
import type { Graph } from '@/workflow/dsl/types';
import {
  baseChain,
  buildCanvasView,
  downstreamOf,
  historySource,
  MAX_BASE_CHAIN,
  nodesFromState,
  nodesFromSteps,
  type RunLookups,
  sameView,
  turnSource,
  type ViewSource,
} from './canvasView';
import { listItem, stepOut } from './testing/fixtures';

let eventSeq = 0;

/** 按顺序把事件并进一份新状态 */
function stateOf(...events: Array<[string, unknown]>): RunState {
  return events.reduce((state, [type, data]) => {
    eventSeq += 1;
    return applyRunEvent(state, { id: `${eventSeq}-0`, type, data: JSON.stringify(data) });
  }, initialRunState());
}

function plain(nodes: ReadonlyMap<string, CanvasNodeRun>): Record<string, CanvasNodeRun> {
  return Object.fromEntries(nodes);
}

/** 开始 → 分类 →（a | b）→ 回复；inner 在 b 里面（只看连线和 parent_id，配置不用全） */
function branchGraph(): Graph {
  const node = (id: string, type: string, parentId: string | null = null) => ({
    id,
    type,
    title: '',
    parent_id: parentId,
    error_policy: null,
    config: {},
  });
  return {
    ...sampleGraph('chat'),
    nodes: [
      node('start', 'start'),
      node('cls', 'question_classifier'),
      node('a', 'llm'),
      node('b', 'llm'),
      node('answer', 'answer'),
      node('inner', 'llm', 'b'),
    ],
    edges: [
      { source: 'start', source_handle: 'out', target: 'cls' },
      { source: 'cls', source_handle: 'c1', target: 'a' },
      { source: 'cls', source_handle: 'c2', target: 'b' },
      { source: 'a', source_handle: 'out', target: 'answer' },
      { source: 'b', source_handle: 'out', target: 'answer' },
    ],
  } as Graph;
}

/** start → kb → x → y → answer */
function lineGraph(): Graph {
  const ids = ['start', 'kb', 'x', 'y', 'answer'];
  return {
    ...sampleGraph('chat'),
    nodes: ids.map((id) => ({ id, type: 'llm', title: '', parent_id: null, config: {} })),
    edges: ids.slice(1).map((id, index) => ({
      source: ids[index] as string,
      source_handle: 'out',
      target: id,
    })),
  } as Graph;
}

/** 拉到的步骤、基准；不在里面的是还没拉到 */
function lookupsOf(
  steps: Record<string, RunStepOut[]>,
  bases: Record<string, string | null> = {},
): RunLookups {
  return { steps: (runId) => steps[runId], baseOf: (runId) => bases[runId] };
}

function reused(sourceRunId: string): CanvasNodeRun {
  return { status: 'reused', elapsedMs: null, errorCode: null, sourceRunId };
}

const RUNNING: CanvasNodeRun = { status: 'running', elapsedMs: null, errorCode: null };

describe('canvas view', () => {
  it('turns the merged events into node states', () => {
    const state = stateOf(
      ['run.start', { run_id: 'r1', agent_id: 'a1', kind: 'chat', debug: true }],
      ['node.start', { node_id: 'start', node_type: 'start', step_id: 's0' }],
      [
        'node.end',
        { node_id: 'start', node_type: 'start', step_id: 's0', status: 'succeeded', elapsed_ms: 3 },
      ],
      [
        'node.end',
        { node_id: 'b', node_type: 'llm', step_id: 's1', status: 'skipped', elapsed_ms: 0 },
      ],
      ['node.start', { node_id: 'a', node_type: 'llm', step_id: 's2' }],
    );
    expect(plain(nodesFromState(state))).toEqual({
      start: { status: 'succeeded', elapsedMs: 3, errorCode: null },
      // 跳过、还在跑的没有耗时
      b: { status: 'skipped', elapsedMs: null, errorCode: null },
      a: { status: 'running', elapsedMs: null, errorCode: null },
    });

    const failed = applyRunEvent(state, {
      id: 'err-0',
      type: 'run.error',
      data: JSON.stringify({
        status: 'failed',
        code: 'NODE_TIMEOUT',
        message: 'timed out',
        retryable: false,
        node_id: 'a',
      }),
    });
    // 运行出错时还在跑的节点被归并成「已停止」，出错的那个标红
    expect(nodesFromState(failed).get('a')).toEqual({
      status: 'failed',
      elapsedMs: null,
      errorCode: 'NODE_TIMEOUT',
    });
  });

  it('carries the tool calls of a node, compared by reference', () => {
    const started = stateOf(
      ['run.start', { run_id: 'r1', agent_id: 'a1', kind: 'chat', debug: true }],
      ['node.start', { node_id: 'a', node_type: 'agent', step_id: 's1' }],
    );
    const calling = stateOf(
      ['run.start', { run_id: 'r1', agent_id: 'a1', kind: 'chat', debug: true }],
      ['node.start', { node_id: 'a', node_type: 'agent', step_id: 's1' }],
      [
        'tool.call',
        {
          node_id: 'a',
          call_id: 'c1',
          binding_id: 'b1',
          operation: 'search',
          arguments_preview: {},
        },
      ],
    );
    // 没有调用的节点不带这一项
    expect(nodesFromState(started).get('a')).toEqual({
      status: 'running',
      elapsedMs: null,
      errorCode: null,
    });
    const calls = nodesFromState(calling).get('a')?.toolCalls ?? [];
    expect(calls.map((call) => [call.callId, call.operation, call.status])).toEqual([
      ['c1', 'search', 'running'],
    ]);
    const view = (state: RunState) => ({
      runId: 'r1',
      baseRunId: null,
      nodes: nodesFromState(state),
    });
    expect(sameView(view(started), view(calling))).toBe(false);
    expect(sameView(view(calling), view(calling))).toBe(true);
  });

  it('takes the last step of each node from the step list', () => {
    const nodes = nodesFromSteps([
      stepOut({
        id: 's1',
        node_id: 'a',
        status: 'failed',
        error: { code: 'MODEL_ERROR', message: '' },
      }),
      stepOut({ id: 's2', node_id: 'a', attempt: 2, elapsed_ms: 900 }),
      stepOut({ id: 's3', node_id: 'b', status: 'skipped', elapsed_ms: 0 }),
    ]);
    expect(plain(nodes)).toEqual({
      a: { status: 'succeeded', elapsedMs: 900, errorCode: null },
      b: { status: 'skipped', elapsedMs: null, errorCode: null },
    });
  });

  it('shows a node inside a container by its rounds', () => {
    const round = (index: number, total: number | null) => ({
      node_id: 'inner',
      step_id: `s${index}`,
      parent_step_id: 'p1',
      iteration_index: index,
      iteration_total: total,
    });
    const live = stateOf(
      ['node.start', { ...round(0, 2), node_type: 'llm', attempt: 1 }],
      ['node.start', { ...round(1, 2), node_type: 'llm', attempt: 1 }],
      ['node.end', { ...round(0, 2), status: 'succeeded', elapsed_ms: 5 }],
    );
    const running = { status: 'running', elapsedMs: null, errorCode: null };
    expect(nodesFromState(live).get('inner')).toEqual({
      ...running,
      round: { index: 1, total: 2 },
    });
    const view = (state: RunState) => ({
      runId: 'r1',
      baseRunId: null,
      nodes: nodesFromState(state),
    });
    const loop = stateOf(['node.start', { ...round(1, null), node_type: 'llm', attempt: 1 }]);
    expect(sameView(view(live), view(loop))).toBe(false);

    const inner = { node_id: 'inner', parent_step_id: 'p1' };
    const later = '2026-12-22T02:00:01Z';
    const ended = nodesFromSteps([
      stepOut({ ...inner, id: 's0', iteration_index: 0, ended_at: later, elapsed_ms: 7 }),
      stepOut({ ...inner, id: 's1', iteration_index: 1, status: 'failed' }),
    ]);
    expect(ended.get('inner')).toEqual({
      status: 'succeeded',
      elapsedMs: 7,
      errorCode: null,
      round: { index: 0, total: null },
    });
    const busy = nodesFromSteps([
      stepOut({ ...inner, id: 's0', iteration_index: 0, status: 'running', ended_at: null }),
      stepOut({ ...inner, id: 's1', iteration_index: 1 }),
    ]);
    expect(busy.get('inner')).toEqual({ ...running, round: { index: 0, total: null } });
  });

  it('finds the nodes downstream of the selected one, with the nodes of a container', () => {
    expect([...downstreamOf(branchGraph(), 'b')].sort()).toEqual(['answer', 'b', 'inner']);
    expect([...downstreamOf(branchGraph(), 'cls')].sort()).toEqual(
      ['a', 'answer', 'b', 'cls', 'inner'].sort(),
    );
    expect([...downstreamOf(null, 'x')]).toEqual(['x']);
  });

  it('marks what a from-node run reuses from its base run', () => {
    const base = [
      stepOut({ id: 'b0', node_id: 'start', node_type: 'start' }),
      stepOut({ id: 'b1', node_id: 'cls', node_type: 'question_classifier' }),
      stepOut({ id: 'b2', node_id: 'b', status: 'skipped' }),
      stepOut({ id: 'b3', node_id: 'a' }),
      stepOut({ id: 'b4', node_id: 'answer', status: 'failed' }),
    ];
    const source: ViewSource = {
      runId: 'r2',
      mode: 'from_node',
      nodeId: 'a',
      baseRunId: 'r1',
      state: stateOf(['node.start', { node_id: 'a', node_type: 'llm', step_id: 's9' }]),
      fromSteps: false,
    };
    const view = buildCanvasView(source, lookupsOf({ r1: base }, { r1: null }), branchGraph());
    expect(view.runId).toBe('r2');
    expect(view.baseRunId).toBe('r1');
    // 下游的回复还没轮到，不算沿用；基准里失败的不算有结果
    expect(plain(view.nodes)).toEqual({
      a: RUNNING,
      start: reused('r1'),
      cls: reused('r1'),
      b: reused('r1'),
    });

    // 基准运行的步骤还没拉到时只有这次的
    expect([...buildCanvasView(source, lookupsOf({}), branchGraph()).nodes.keys()]).toEqual(['a']);
  });

  it('follows a chain of from-node runs back to the run that has each step', () => {
    // 完整运行 r0 在 x 失败；修好后从 x 运行（r1），又在 y 失败；再从 y 运行（r2）
    const steps = {
      r0: [
        stepOut({ id: 'a0', node_id: 'start' }),
        stepOut({ id: 'a1', node_id: 'kb' }),
        stepOut({ id: 'a2', node_id: 'x', status: 'failed' }),
      ],
      // 沿用的 start、kb 在 r1 里没有步骤行
      r1: [
        stepOut({ id: 'b0', node_id: 'x' }),
        stepOut({ id: 'b1', node_id: 'y', status: 'failed' }),
      ],
    };
    const source: ViewSource = {
      runId: 'r2',
      mode: 'from_node',
      nodeId: 'y',
      baseRunId: 'r1',
      state: stateOf(['node.start', { node_id: 'y', node_type: 'llm', step_id: 'c0' }]),
      fromSteps: false,
    };
    const graph = lineGraph();

    const view = buildCanvasView(source, lookupsOf(steps, { r1: 'r0', r0: null }), graph);
    expect(view.baseRunId).toBe('r1');
    // x 取最近一个有它步骤的 r1（r0 里那次失败了），x 之前的取最早的 r0
    expect(plain(view.nodes)).toEqual({
      y: RUNNING,
      x: reused('r1'),
      start: reused('r0'),
      kb: reused('r0'),
    });

    // r1 的基准还没拉到：先只有 r1 里的
    expect(plain(buildCanvasView(source, lookupsOf(steps), graph).nodes)).toEqual({
      y: RUNNING,
      x: reused('r1'),
    });
    // 近的一层步骤还没拉到时停在那里，不先画更早的
    const farOnly = lookupsOf({ r0: steps.r0 }, { r1: 'r0', r0: null });
    expect(plain(buildCanvasView(source, farOnly, graph).nodes)).toEqual({ y: RUNNING });
  });

  it('stops the base chain at a loop or after a fixed number of runs', () => {
    expect(baseChain('r1', (runId) => ({ r1: 'r2', r2: 'r1' })[runId])).toEqual(['r1', 'r2']);
    expect(baseChain('r1', () => null)).toEqual(['r1']);
    const endless = baseChain('r1', (runId) => `r${Number(runId.slice(1)) + 1}`);
    expect(endless).toHaveLength(MAX_BASE_CHAIN);
    expect(endless.at(-1)).toBe(`r${MAX_BASE_CHAIN}`);
  });

  it('draws a history run from its steps, the events of its stream winning', () => {
    const item = listItem({ id: 'r5', mode: 'full' });
    const steps = [stepOut({ node_id: 'start' }), stepOut({ id: 's2', node_id: 'agent' })];
    const state = stateOf([
      'node.start',
      { node_id: 'answer', node_type: 'answer', step_id: 's3' },
    ]);
    const view = buildCanvasView(historySource({ item, state }), lookupsOf({ r5: steps }), null);
    expect([...view.nodes.keys()]).toEqual(['start', 'agent', 'answer']);
    expect(view.nodes.get('answer')?.status).toBe('running');
    expect(view.baseRunId).toBeNull();
  });

  it('describes session turns and history items as view sources', () => {
    const state = initialRunState();
    expect(turnSource(null)).toBeNull();
    expect(
      turnSource({
        key: 1,
        runId: 'r3',
        request: { mode: 'single_node', nodeId: 'agent', nodeInputs: {} },
        state,
      }),
    ).toEqual({
      runId: 'r3',
      mode: 'single_node',
      nodeId: 'agent',
      baseRunId: null,
      state,
      fromSteps: false,
    });
    const item = listItem({ id: 'r4', mode: 'from_node', node_id: 'a', base_run_id: 'r1' });
    expect(historySource({ item, state: null })).toEqual({
      runId: 'r4',
      mode: 'from_node',
      nodeId: 'a',
      baseRunId: 'r1',
      state: null,
      fromSteps: true,
    });
  });

  it('tells when two views show the same thing', () => {
    const one = {
      runId: 'r1',
      baseRunId: null,
      nodes: new Map([['a', { status: 'running' as const, elapsedMs: null, errorCode: null }]]),
    };
    const same = { ...one, nodes: new Map(one.nodes) };
    const ended = {
      ...one,
      nodes: new Map([['a', { status: 'succeeded' as const, elapsedMs: 5, errorCode: null }]]),
    };
    const fromBase = { ...one, nodes: new Map([['a', reused('r0')]]) };
    const fromOlder = { ...one, nodes: new Map([['a', reused('r-1')]]) };
    expect(sameView(one, same)).toBe(true);
    expect(sameView(one, ended)).toBe(false);
    expect(sameView(fromBase, { ...fromBase, nodes: new Map(fromBase.nodes) })).toBe(true);
    expect(sameView(fromBase, fromOlder)).toBe(false);
    expect(sameView(one, { ...one, runId: 'r2' })).toBe(false);
    expect(sameView(null, null)).toBe(true);
    expect(sameView(one, null)).toBe(false);
  });
});
