import { describe, expect, it } from 'vitest';
import type { SseEvent } from '../sse/stream';
import { applyRunEvent, initialRunState } from './reducer';
import type { RunEventName, RunEventPayload, RunState, ToolCallState } from './types';

type DataOf<E extends RunEventName> = Extract<RunEventPayload, { event: E }>['data'];

let eventSeq = 0;

/** data 按生成的 RunEvent 写；id 每条都不同 */
function event<E extends RunEventName>(type: E, data: DataOf<E>): SseEvent {
  eventSeq += 1;
  return { id: `t${eventSeq}-0`, type, data: JSON.stringify(data) };
}

function replay(events: readonly SseEvent[], from: RunState = initialRunState()): RunState {
  return events.reduce(applyRunEvent, from);
}

function start(stepId = 's1', attempt = 1): SseEvent {
  return event('node.start', { node_id: 'agent', node_type: 'agent', step_id: stepId, attempt });
}

function end(status: DataOf<'node.end'>['status'], stepId = 's1'): SseEvent {
  return event('node.end', { node_id: 'agent', step_id: stepId, status, elapsed_ms: 50 });
}

function call(callId: string, args: unknown = { q: callId }): SseEvent {
  return event('tool.call', {
    node_id: 'agent',
    call_id: callId,
    binding_id: 'bind_1',
    operation: 'search_orders',
    arguments_preview: args,
  });
}

function result(callId: string, status: DataOf<'tool.result'>['status']): SseEvent {
  return event('tool.result', {
    node_id: 'agent',
    call_id: callId,
    status,
    elapsed_ms: 320,
    result_preview: { rows: 2 },
  });
}

function callsOf(state: RunState): readonly ToolCallState[] {
  return state.nodes.agent?.toolCalls ?? [];
}

const SEARCH: ToolCallState = {
  callId: 'c1',
  bindingId: 'bind_1',
  operation: 'search_orders',
  agentId: null,
  childRunId: null,
  skill: null,
  argumentsPreview: { q: 'c1' },
  status: 'succeeded',
  elapsedMs: 320,
  resultPreview: { rows: 2 },
};

describe('tool calls', () => {
  it('pairs tool.call and tool.result by call_id on the node', () => {
    const running = replay([start(), call('c1'), call('c2')]);
    expect(callsOf(running).map((item) => [item.callId, item.status])).toEqual([
      ['c1', 'running'],
      ['c2', 'running'],
    ]);
    expect(callsOf(running)[0]).toEqual({
      ...SEARCH,
      status: 'running',
      elapsedMs: null,
      resultPreview: null,
    });

    const done = replay([result('c2', 'failed'), result('c1', 'succeeded')], running);
    expect(callsOf(done)).toEqual([
      SEARCH,
      { ...SEARCH, callId: 'c2', argumentsPreview: { q: 'c2' }, status: 'failed' },
    ]);
  });

  it('ends the same when a result comes before its call or events repeat', () => {
    const inOrder = replay([start(), call('c1'), result('c1', 'succeeded')]);
    const resultFirst = replay([start(), result('c1', 'succeeded'), call('c1')]);
    // 同一次调用的事件补发了两遍（续传时 id 不同）
    const repeated = replay([
      start(),
      call('c1'),
      call('c1'),
      result('c1', 'succeeded'),
      call('c1'),
      result('c1', 'succeeded'),
    ]);
    for (const state of [inOrder, resultFirst, repeated]) {
      expect(callsOf(state)).toEqual([SEARCH]);
    }
    // 只有结果、没有调用时操作和参数空着
    expect(callsOf(replay([start(), result('c9', 'rejected')]))[0]).toMatchObject({
      callId: 'c9',
      bindingId: null,
      operation: null,
      argumentsPreview: null,
      status: 'rejected',
    });
  });

  it('keeps the calls of a paused node when the same step resumes', () => {
    // 要确认的调用在暂停之前发 tool.call；暂停时还没有结果的在等确认
    const paused = replay([start(), call('c1'), end('paused')]);
    expect(paused.nodes.agent?.status).toBe('paused');
    expect(callsOf(paused)[0]?.status).toBe('pending');

    const resumed = replay([start(), result('c1', 'succeeded'), end('succeeded')], paused);
    expect(resumed.nodes.agent?.status).toBe('succeeded');
    expect(callsOf(resumed)).toEqual([SEARCH]);
  });

  it('starts over on a retry and stops calls that never got a result', () => {
    const failed = replay([start(), call('node'), end('failed')]);
    expect(callsOf(failed)[0]?.status).toBe('cancelled');

    const retried = replay([start('s1', 2)], failed);
    expect(callsOf(retried)).toEqual([]);
    expect(callsOf(replay([call('node')], retried))[0]?.status).toBe('running');
    // 循环里的下一轮（另一个步骤）也从头记
    expect(callsOf(replay([start('s2')], replay([start(), call('c1')])))).toEqual([]);
  });

  it('stops the calls still running when the run ends', () => {
    const state = replay([
      start(),
      call('c1'),
      call('c2'),
      result('c1', 'succeeded'),
      event('run.end', { status: 'cancelled', elapsed_ms: 1 }),
    ]);
    expect(state.nodes.agent?.status).toBe('cancelled');
    expect(callsOf(state).map((item) => item.status)).toEqual(['succeeded', 'cancelled']);
  });

  it('marks the calls still awaiting confirmation as not run when the node ends', () => {
    const paused = replay([start(), call('c1'), call('c2'), result('c1', 'succeeded')]);
    const waiting = replay([call('c3'), end('paused')], paused);
    expect(callsOf(waiting).map((item) => item.status)).toEqual([
      'succeeded',
      'pending',
      'pending',
    ]);
    // 恢复后：c2 被拒（耗时为 0），c3 还没执行节点就失败了，不会再有 tool.result
    const failed = replay(
      [
        start(),
        event('tool.result', {
          node_id: 'agent',
          call_id: 'c2',
          status: 'rejected',
          elapsed_ms: 0,
        }),
        end('failed'),
      ],
      waiting,
    );
    expect(callsOf(failed).map((item) => [item.status, item.elapsedMs])).toEqual([
      ['succeeded', 320],
      ['rejected', 0],
      ['skipped', null],
    ]);
    // 停着时运行被取消：等确认的同样未执行
    const cancelled = replay([event('run.end', { status: 'cancelled', elapsed_ms: 1 })], waiting);
    expect(callsOf(cancelled).map((item) => item.status)).toEqual([
      'succeeded',
      'skipped',
      'skipped',
    ]);
    // 停着时才到的 tool.call（乱序）也在等确认
    expect(callsOf(replay([call('c4')], waiting)).at(-1)?.status).toBe('pending');
  });

  it('keeps what a skill call does, also when its result comes first', () => {
    // 键可能不带：没有的归并成 null
    const activate = event('tool.call', {
      node_id: 'agent',
      call_id: 'c1',
      binding_id: 'bind_sk',
      skill: { action: 'activate', name: 'weekly-report' },
      arguments_preview: { skill: 'weekly-report' },
    });
    const run = event('tool.call', {
      node_id: 'agent',
      call_id: 'c2',
      binding_id: 'bind_sk',
      operation: 'render',
      skill: { action: 'run', name: 'weekly-report', path: null, script: 'render' },
      arguments_preview: { args: ['--week', '51'] },
    });
    const state = replay([start(), activate, result('c2', 'succeeded'), run, call('c3')]);
    expect(callsOf(state).map((item) => item.skill)).toEqual([
      { action: 'activate', name: 'weekly-report', path: null, script: null },
      { action: 'run', name: 'weekly-report', path: null, script: 'render' },
      null,
    ]);
    // 跑脚本就是调绑定的一个操作；结果先到时没有这些
    expect(callsOf(state)[1]).toMatchObject({ operation: 'render', status: 'succeeded' });
    expect(callsOf(replay([start(), result('c9', 'rejected')]))[0]?.skill).toBeNull();
  });

  it('records calls that come before node.start and keeps them for that step', () => {
    const early = replay([call('c1')]);
    expect(early.nodes.agent).toMatchObject({ status: 'running', stepId: null });
    const state = replay([start(), result('c1', 'succeeded')], early);
    expect(state.nodes.agent?.stepId).toBe('s1');
    expect(callsOf(state)).toEqual([SEARCH]);
  });
});
