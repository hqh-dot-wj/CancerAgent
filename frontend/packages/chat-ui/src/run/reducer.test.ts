import { describe, expect, it } from 'vitest';
import type { SseEvent } from '../sse/stream';
import { applyRunEvent, initialRunState, isTerminalRunEvent } from './reducer';
import type { RunEventName, RunEventPayload, RunState } from './types';

type DataOf<E extends RunEventName> = Extract<RunEventPayload, { event: E }>['data'];

/** data 按生成的 RunEvent 写：字段和后端对不上时，类型检查就过不了 */
function event<E extends RunEventName>(id: string, type: E, data: DataOf<E>): SseEvent {
  return { id, type, data: JSON.stringify(data) };
}

function replay(events: readonly SseEvent[], from: RunState = initialRunState()): RunState {
  return events.reduce(applyRunEvent, from);
}

function citation(paragraphId: string): DataOf<'retrieval.done'>['citations'][number] {
  return {
    paragraph_id: paragraphId,
    kb_id: 'kb1',
    document_id: 'd1',
    document_name: '员工手册.pdf',
    title_path: ['第一章'],
    page_start: 1,
    page_end: 2,
    score: 0.8,
  };
}

const RUN_START = event('1-0', 'run.start', {
  run_id: 'r1',
  agent_id: 'a1',
  agent_version_id: null,
  kind: 'chat',
  debug: true,
});
const USAGE = { input_tokens: 10, output_tokens: 5, cost_cny: 0.01 };
const LLM_TOKENS = { input: 10, output: 5 };

/** 一次对话型运行：跳过一个节点，检索两次（有重复的段落），两个回复节点交替输出 */
const CHAT_RUN: SseEvent[] = [
  RUN_START,
  event('2-0', 'node.end', { node_id: 'branch', step_id: 's0', status: 'skipped', elapsed_ms: 0 }),
  event('3-0', 'node.start', {
    node_id: 'kr',
    node_type: 'knowledge_retrieval',
    step_id: 's1',
    attempt: 1,
  }),
  event('4-0', 'retrieval.done', { node_id: 'kr', citations: [citation('p1'), citation('p2')] }),
  event('5-0', 'retrieval.done', { node_id: 'kr', citations: [citation('p2'), citation('p3')] }),
  event('6-0', 'node.end', {
    node_id: 'kr',
    step_id: 's1',
    status: 'succeeded',
    elapsed_ms: 30,
    tokens: { input: 0, output: 0 },
  }),
  event('7-0', 'node.start', { node_id: 'llm', node_type: 'llm', step_id: 's2', attempt: 1 }),
  event('8-0', 'delta', { node_id: 'answer_a', text: '你' }),
  event('9-0', 'delta', { node_id: 'answer_b', text: '甲' }),
  event('10-0', 'delta', { node_id: 'answer_a', text: '好' }),
  event('11-0', 'delta', { node_id: 'answer_b', text: '乙' }),
  event('12-0', 'node.end', {
    node_id: 'llm',
    step_id: 's2',
    status: 'succeeded',
    elapsed_ms: 1200,
    tokens: LLM_TOKENS,
  }),
  event('13-0', 'run.end', {
    status: 'succeeded',
    answer: '你好甲乙',
    usage: USAGE,
    elapsed_ms: 1500,
  }),
];

const CONFIRM: DataOf<'tool.confirm_required'> = {
  item_id: 'i1',
  kind: 'tool_confirmation',
  node_id: 'agent',
  step_id: 's5',
  created_at: '2026-12-22T10:00:00+08:00',
  deadline_at: '2026-12-22T10:30:00+08:00',
  tool: {
    binding_id: 'bind_1',
    operation: 'create_order',
    title: '下单',
    tool_name: '订单系统',
    description: '',
    arguments: { sku: 'A-100', count: 2 },
    side_effect: true,
  },
};

const REVIEW: DataOf<'human_input.required'> = {
  item_id: 'i2',
  kind: 'human_input',
  node_id: 'review',
  step_id: 's6',
  created_at: '2026-12-22T10:00:00+08:00',
  deadline_at: '2026-12-22T10:30:00+08:00',
  form: {
    title: '审核回复',
    content: '**请确认**',
    fields: [],
    actions: [{ id: 'approve', label: '通过', style: 'primary' }],
  },
};

describe('applyRunEvent', () => {
  it('starts queued and empty', () => {
    const state = initialRunState();
    expect(state).toMatchObject({ status: 'queued', runId: null, segments: [], lastEventId: null });
    expect(state.seenIds.size).toBe(0);
  });

  it('folds a chat run into node states, citations and answer segments', () => {
    expect(replay(CHAT_RUN)).toEqual({
      status: 'succeeded',
      runId: 'r1',
      nodes: {
        branch: {
          status: 'skipped',
          stepId: 's0',
          elapsedMs: 0,
          tokens: null,
          error: null,
          toolCalls: [],
        },
        kr: {
          status: 'succeeded',
          stepId: 's1',
          elapsedMs: 30,
          tokens: { input: 0, output: 0 },
          error: null,
          toolCalls: [],
        },
        llm: {
          status: 'succeeded',
          stepId: 's2',
          elapsedMs: 1200,
          tokens: LLM_TOKENS,
          error: null,
          toolCalls: [],
        },
      },
      segments: [
        { nodeId: 'answer_a', text: '你好' },
        { nodeId: 'answer_b', text: '甲乙' },
      ],
      answer: '你好甲乙',
      outputs: null,
      citations: [citation('p1'), citation('p2'), citation('p3')],
      pending: [],
      seenItems: new Set(),
      handledItems: new Set(),
      serverItems: null,
      usage: USAGE,
      elapsedMs: 1500,
      error: null,
      seenIds: new Set(CHAT_RUN.map(({ id }) => id)),
      lastEventId: '13-0',
    });
  });

  it('ends with the same state after replays, late resends and duplicates', () => {
    const once = replay(CHAT_RUN);
    // 页面刷新后从头重放
    expect(replay([...CHAT_RUN, ...CHAT_RUN])).toEqual(once);
    // 每条都收到两次
    expect(replay(CHAT_RUN.flatMap((item) => [item, item]))).toEqual(once);
    // 续传时从更早的 id 补发了一段，夹在后面的事件之间
    const late = [...CHAT_RUN.slice(0, 10), ...CHAT_RUN.slice(2, 9), ...CHAT_RUN.slice(10)];
    expect(replay(late)).toEqual(once);
  });

  it('splits interleaved deltas by answer node, in order of first appearance', () => {
    const state = replay([
      event('1', 'delta', { node_id: 'a', text: 'A1' }),
      event('2', 'delta', { node_id: 'b', text: 'B1' }),
      event('3', 'delta', { node_id: 'a', text: 'A2' }),
      event('4', 'delta', { node_id: 'c', text: 'C1' }),
      event('5', 'delta', { node_id: 'b', text: 'B2' }),
    ]);
    expect(state.segments).toEqual([
      { nodeId: 'a', text: 'A1A2' },
      { nodeId: 'b', text: 'B1B2' },
      { nodeId: 'c', text: 'C1' },
    ]);
  });

  it('keeps only the answer when the stream had expired and just the final event came', () => {
    const state = replay([
      event('1734840000000-0', 'run.end', { status: 'succeeded', answer: '你好', elapsed_ms: 900 }),
    ]);
    expect(state).toMatchObject({ status: 'succeeded', segments: [], answer: '你好', usage: null });
  });

  it('stores the outputs of a task run', () => {
    const outputs = { summary: '第一行\n第二行', items: [1, 2] };
    const state = replay([event('1', 'run.end', { status: 'succeeded', outputs, elapsed_ms: 10 })]);
    expect(state).toMatchObject({ status: 'succeeded', outputs, answer: null, elapsedMs: 10 });
  });

  it('records run.error with its code, retryable flag and node', () => {
    const failed = replay([
      RUN_START,
      event('2-0', 'run.error', {
        status: 'failed',
        code: 'MODEL_ERROR',
        message: '模型返回了错误',
        retryable: false,
        node_id: 'llm',
      }),
    ]);
    expect(failed.status).toBe('failed');
    expect(failed.error).toEqual({
      code: 'MODEL_ERROR',
      message: '模型返回了错误',
      retryable: false,
      nodeId: 'llm',
    });
    const interrupted = replay([
      event('1', 'run.error', {
        status: 'interrupted',
        code: 'INTERRUPTED',
        message: '运行中断',
        retryable: true,
      }),
    ]);
    expect(interrupted).toMatchObject({
      status: 'interrupted',
      error: { retryable: true, nodeId: null },
    });
  });

  it.each([
    event('9-0', 'run.end', { status: 'cancelled', elapsed_ms: 50 }),
    event('9-0', 'run.end', { status: 'succeeded', elapsed_ms: 50 }),
    event('9-0', 'run.error', {
      status: 'failed',
      code: 'RUN_TIMEOUT',
      message: '超时',
      retryable: true,
    }),
  ])('cancels the nodes still running when the run ends ($data)', (end) => {
    const error = { code: 'MODEL_ERROR', message: '模型返回了错误' };
    const state = replay([
      event('1-0', 'node.start', {
        node_id: 'answer',
        node_type: 'answer',
        step_id: 's1',
        attempt: 1,
      }),
      event('2-0', 'node.start', { node_id: 'llm', node_type: 'llm', step_id: 's2', attempt: 1 }),
      event('3-0', 'node.end', {
        node_id: 'llm',
        step_id: 's2',
        status: 'failed',
        elapsed_ms: 5,
        error,
      }),
      event('4-0', 'node.end', {
        node_id: 'branch',
        step_id: 's3',
        status: 'skipped',
        elapsed_ms: 0,
      }),
      end,
    ]);
    const node = { tokens: null, error: null, toolCalls: [] };
    expect(state.nodes).toEqual({
      answer: { ...node, status: 'cancelled', stepId: 's1', elapsedMs: null },
      llm: { ...node, status: 'failed', stepId: 's2', elapsedMs: 5, error },
      branch: { ...node, status: 'skipped', stepId: 's3', elapsedMs: 0 },
    });
  });

  it('shows the last attempt of a retried node', () => {
    const error = { code: 'NODE_TIMEOUT', message: '节点超时' };
    const running = replay([
      event('1', 'node.start', { node_id: 'llm', node_type: 'llm', step_id: 's1', attempt: 1 }),
      event('2', 'node.end', {
        node_id: 'llm',
        step_id: 's1',
        status: 'failed',
        elapsed_ms: 5,
        error,
      }),
      event('3', 'node.start', { node_id: 'llm', node_type: 'llm', step_id: 's1', attempt: 2 }),
    ]);
    expect(running.nodes.llm).toEqual({
      status: 'running',
      stepId: 's1',
      elapsedMs: null,
      tokens: null,
      error: null,
      toolCalls: [],
    });
  });

  it('collects pending items by item_id and pauses; the end of the run clears them', () => {
    const paused = replay([
      RUN_START,
      event('2-0', 'tool.confirm_required', CONFIRM),
      event('3-0', 'human_input.required', REVIEW),
      event('4-0', 'tool.confirm_required', CONFIRM),
    ]);
    expect(paused.status).toBe('paused');
    expect(paused.pending).toEqual([CONFIRM, REVIEW]);
    const cancelled = applyRunEvent(
      paused,
      event('5-0', 'run.end', { status: 'cancelled', elapsed_ms: 1 }),
    );
    expect(cancelled).toMatchObject({ status: 'cancelled', pending: [] });
  });

  it('keeps a finished run finished', () => {
    const state = replay([
      event('1', 'run.error', {
        status: 'failed',
        code: 'INTERNAL_ERROR',
        message: '出错了',
        retryable: false,
      }),
      event('2', 'run.start', {
        run_id: 'r1',
        agent_id: 'a1',
        agent_version_id: null,
        kind: 'chat',
        debug: true,
      }),
      event('3', 'tool.confirm_required', CONFIRM),
    ]);
    expect(state).toMatchObject({ status: 'failed', pending: [], lastEventId: '3' });
  });

  it('returns the very same state for unknown events and data it cannot read', () => {
    const state = replay([RUN_START]);
    const unreadable: SseEvent[] = [
      { id: 'x1', type: 'message', data: '{}' },
      { id: 'x2', type: 'delta', data: 'not json' },
      { id: 'x3', type: 'delta', data: '[1, 2]' },
      { id: 'x4', type: 'delta', data: 'null' },
      { id: 'x5', type: 'retrieval.done', data: '{"node_id":"kr","citations":null}' },
      { id: 'x6', type: 'toString', data: '{}' },
    ];
    for (const item of unreadable) expect(applyRunEvent(state, item)).toBe(state);
  });

  it('applies events without an id every time, without touching lastEventId', () => {
    const delta: SseEvent = { id: '', type: 'delta', data: '{"node_id":"a","text":"哈"}' };
    const state = replay([RUN_START, delta, delta]);
    expect(state.segments).toEqual([{ nodeId: 'a', text: '哈哈' }]);
    expect(state.lastEventId).toBe('1-0');
    expect(state.seenIds).toEqual(new Set(['1-0']));
  });

  it('never changes the state it is given', () => {
    const before = replay(CHAT_RUN.slice(0, 9));
    const snapshot = structuredClone(before);
    replay(CHAT_RUN.slice(9), before);
    applyRunEvent(before, CHAT_RUN[3] ?? RUN_START);
    expect(before).toEqual(snapshot);
  });
});

describe('isTerminalRunEvent', () => {
  it('is true only for run.end and run.error', () => {
    expect(['run.end', 'run.error'].map(isTerminalRunEvent)).toEqual([true, true]);
    expect(['run.start', 'node.end', 'delta', 'message', ''].map(isTerminalRunEvent)).toEqual([
      false,
      false,
      false,
      false,
      false,
    ]);
  });
});
