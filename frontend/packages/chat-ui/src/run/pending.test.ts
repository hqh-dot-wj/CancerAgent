import { describe, expect, it } from 'vitest';
import type { SseEvent } from '../sse/stream';
import { applyRunEvent, dismissPending, initialRunState, replacePending } from './reducer';
import type { RunEventName, RunEventPayload, RunState } from './types';

type DataOf<E extends RunEventName> = Extract<RunEventPayload, { event: E }>['data'];

let eventSeq = 0;

/** data 按生成的 RunEvent 写；id 每条都不同 */
function event<E extends RunEventName>(type: E, data: DataOf<E>): SseEvent {
  eventSeq += 1;
  return { id: `${eventSeq}-0`, type, data: JSON.stringify(data) };
}

function replay(events: readonly SseEvent[], from: RunState = initialRunState()): RunState {
  return events.reduce(applyRunEvent, from);
}

function confirmation(itemId: string, stepId = 's1'): DataOf<'tool.confirm_required'> {
  return {
    item_id: itemId,
    kind: 'tool_confirmation',
    node_id: 'agent',
    step_id: stepId,
    created_at: '2026-12-22T10:00:00+08:00',
    deadline_at: '2026-12-22T10:30:00+08:00',
    tool: {
      binding_id: 'bind_1',
      operation: 'create_order',
      title: '下单',
      tool_name: '订单系统',
      description: '',
      arguments: { sku: itemId },
      side_effect: true,
    },
  };
}

function review(itemId: string): DataOf<'human_input.required'> {
  return {
    item_id: itemId,
    kind: 'human_input',
    node_id: 'review',
    step_id: 's9',
    created_at: '2026-12-22T10:00:00+08:00',
    deadline_at: '2026-12-22T10:30:00+08:00',
    form: {
      title: '审核',
      content: '',
      fields: [],
      actions: [{ id: 'ok', label: '通过', style: 'primary' }],
    },
  };
}

function ids(state: RunState): string[] {
  return state.pending.map((item) => item.item_id);
}

const START = event('run.start', {
  run_id: 'r1',
  agent_id: 'a1',
  agent_version_id: null,
  kind: 'chat',
  debug: true,
});
const AGENT_START = event('node.start', {
  node_id: 'agent',
  node_type: 'agent',
  step_id: 's1',
  attempt: 1,
});
const AGENT_PAUSED = event('node.end', {
  node_id: 'agent',
  step_id: 's1',
  status: 'paused',
  elapsed_ms: 10,
});
const AGENT_RESUMED = event('node.start', {
  node_id: 'agent',
  node_type: 'agent',
  step_id: 's1',
  attempt: 1,
});

/** 第一次暂停（i0）处理完、恢复；第二次暂停一次停下两项（i1、i2） */
const TWO_PAUSES: SseEvent[] = [
  START,
  AGENT_START,
  AGENT_PAUSED,
  event('tool.confirm_required', confirmation('i0')),
  AGENT_RESUMED,
  event('node.end', { node_id: 'agent', step_id: 's1', status: 'paused', elapsed_ms: 20 }),
  event('tool.confirm_required', confirmation('i1')),
  event('human_input.required', review('i2')),
];

describe('pending items', () => {
  it('pauses on a pending item and resumes on the next event of another kind', () => {
    const paused = replay([START, AGENT_START, AGENT_PAUSED]);
    expect(paused).toMatchObject({ status: 'running', nodes: { agent: { status: 'paused' } } });

    const waiting = replay([event('tool.confirm_required', confirmation('i1'))], paused);
    expect(waiting.status).toBe('paused');
    expect(ids(waiting)).toEqual(['i1']);

    // 恢复：引擎对同一个 step_id 再发一次 node.start
    const resumed = replay([AGENT_RESUMED], waiting);
    expect(resumed).toMatchObject({
      status: 'running',
      pending: [],
      nodes: { agent: { status: 'running', stepId: 's1' } },
    });
    const ended = replay(
      [event('node.end', { node_id: 'agent', step_id: 's1', status: 'succeeded', elapsed_ms: 30 })],
      resumed,
    );
    expect(ended.nodes.agent?.status).toBe('succeeded');
  });

  it('replays two pauses into the second batch only', () => {
    const state = replay(TWO_PAUSES);
    expect(state.status).toBe('paused');
    expect(ids(state)).toEqual(['i1', 'i2']);
  });

  it('takes what is left after a submission and keeps handled items out of a replay', () => {
    const paused = replay(TWO_PAUSES);
    // 处理了 i1：去掉它，剩下的以接口为准
    const left = replacePending(dismissPending(paused, 'i1'), [review('i2')]);
    expect(left.status).toBe('paused');
    expect(ids(left)).toEqual(['i2']);
    // 处理完最后一项：接口返回空，运行已经恢复
    const done = replacePending(dismissPending(left, 'i2'), []);
    expect(done).toMatchObject({ status: 'running', pending: [] });
  });

  it('ends with the same items whether the server list or the replay comes first', () => {
    const remaining = [review('i2')];
    // 页面刷新后：GET /runs/{id} 说只剩 i2，流从头重放（i1 在别处处理过了）
    const serverFirst = replay(TWO_PAUSES, replacePending(initialRunState(), remaining));
    const replayFirst = replacePending(replay(TWO_PAUSES), remaining);
    for (const state of [serverFirst, replayFirst]) {
      expect(state.status).toBe('paused');
      expect(ids(state)).toEqual(['i2']);
    }
    // 重放到一半时接口的结果到了
    const halfway = replay(
      TWO_PAUSES.slice(TWO_PAUSES.length - 1),
      replacePending(replay(TWO_PAUSES.slice(0, -1)), remaining),
    );
    expect(ids(halfway)).toEqual(['i2']);
  });

  it('keeps the server items while the replay goes through earlier pauses', () => {
    const held = replacePending(initialRunState(), [review('i2')]);
    expect(held.status).toBe('paused');
    // 第一次暂停的项和它的恢复：流还没到接口给的那一批，卡片不动
    const early = replay(TWO_PAUSES.slice(0, 5), held);
    expect(early.status).toBe('paused');
    expect(ids(early)).toEqual(['i2']);
    // 这一批恢复以后，下一批照常加
    const next = replay(
      [
        ...TWO_PAUSES.slice(5),
        event('node.start', { node_id: 'agent', node_type: 'agent', step_id: 's1', attempt: 1 }),
        event('tool.confirm_required', confirmation('i3')),
      ],
      early,
    );
    expect(next.status).toBe('paused');
    expect(ids(next)).toEqual(['i3']);
  });

  it('does nothing with an empty or an outdated server list', () => {
    const paused = replay(TWO_PAUSES);
    expect(replacePending(paused, [])).toBe(paused);
    // 流已经过了 i0 那一批：接口的结果是旧的
    expect(replacePending(paused, [confirmation('i0')])).toBe(paused);
    // 只剩处理过的项
    const dismissed = dismissPending(paused, 'i1');
    expect(replacePending(dismissed, [confirmation('i1')])).toBe(dismissed);
  });

  it('keeps an item handled here out even if the server list was older', () => {
    const held = replacePending(initialRunState(), [review('i2')]);
    // 流还没重放到 i2 时就提交了它：重放到时不再加回来
    const handled = dismissPending(held, 'i2');
    expect(handled).toMatchObject({ status: 'running', pending: [], serverItems: null });
    const replayed = replay(TWO_PAUSES, handled);
    expect(ids(replayed)).not.toContain('i2');
    // 别处处理掉的 i1 流里不知道：自己处理完最后一项后运行恢复，恢复事件把它清掉
    const resumed = replay(
      [event('node.start', { node_id: 'agent', node_type: 'agent', step_id: 's1', attempt: 1 })],
      replayed,
    );
    expect(resumed).toMatchObject({ status: 'running', pending: [] });
  });

  it('never brings items back after the run ended', () => {
    const ended = replay([
      ...TWO_PAUSES,
      event('run.end', { status: 'cancelled', elapsed_ms: 1 }),
      event('tool.confirm_required', confirmation('i4')),
    ]);
    expect(ended).toMatchObject({ status: 'cancelled', pending: [], serverItems: null });
    expect(replacePending(ended, [confirmation('i4')])).toBe(ended);
    expect(dismissPending(ended, 'i4').status).toBe('cancelled');
    // 停着时被取消：停着的节点改成已停止
    expect(ended.nodes.agent?.status).toBe('cancelled');
  });
});
