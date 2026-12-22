import { describe, expect, it } from 'vitest';
import type { SseEvent } from '../sse/stream';
import { applyRunEvent, initialRunState } from './reducer';
import type { RunEventName, RunEventPayload, RunState } from './types';

type DataOf<E extends RunEventName> = Extract<RunEventPayload, { event: E }>['data'];

function event<E extends RunEventName>(id: string, type: E, data: DataOf<E>): SseEvent {
  return { id, type, data: JSON.stringify(data) };
}

function replay(events: readonly SseEvent[]): RunState {
  return events.reduce(applyRunEvent, initialRunState());
}

const TOTAL = 3;

/** 迭代 it（步骤 p1）里模板 tpl 的第 index 轮，步骤 id 是 s<index> */
function roundStart(id: string, index: number): SseEvent {
  return event(id, 'node.start', {
    node_id: 'tpl',
    node_type: 'template',
    step_id: `s${index}`,
    attempt: 1,
    parent_step_id: 'p1',
    iteration_index: index,
    iteration_total: TOTAL,
  });
}

function roundEnd(
  id: string,
  index: number,
  status: DataOf<'node.end'>['status'] = 'succeeded',
): SseEvent {
  return event(id, 'node.end', {
    node_id: 'tpl',
    step_id: `s${index}`,
    status,
    elapsed_ms: index + 1,
    parent_step_id: 'p1',
    iteration_index: index,
    iteration_total: TOTAL,
  });
}

describe('rounds of a node inside a container', () => {
  it('stays running while any round runs, then shows the round that ended last', () => {
    const running = replay([roundStart('1', 0), roundStart('2', 1), roundEnd('3', 0)]);
    expect(running.nodes.tpl).toMatchObject({
      status: 'running',
      stepId: 's1',
      round: { index: 1, total: TOTAL, parentStepId: 'p1', running: ['s1'] },
    });
    const ended = replay([
      roundStart('1', 0),
      roundStart('2', 1),
      roundEnd('3', 1),
      roundStart('4', 2),
      roundEnd('5', 2),
      roundEnd('6', 0, 'failed'),
    ]);
    expect(ended.nodes.tpl).toMatchObject({
      status: 'failed',
      stepId: 's0',
      elapsedMs: 1,
      round: { index: 0, total: TOTAL, running: [] },
    });
  });

  it('counts a retried round once, and a skipped round without a start', () => {
    const retried = replay([roundStart('1', 0), roundStart('2', 0), roundStart('3', 1)]);
    expect(retried.nodes.tpl?.round?.running).toEqual(['s0', 's1']);
    const skipped = replay([roundStart('1', 0), roundEnd('2', 1, 'skipped')]);
    expect(skipped.nodes.tpl).toMatchObject({ status: 'running', round: { running: ['s0'] } });
    expect(replay([roundEnd('1', 1, 'skipped')]).nodes.tpl).toMatchObject({
      status: 'skipped',
      round: { index: 1, running: [] },
    });
  });

  it('starts over when the container runs again, and has no total in a loop', () => {
    const again = event('3', 'node.start', {
      node_id: 'tpl',
      node_type: 'template',
      step_id: 's9',
      attempt: 1,
      parent_step_id: 'p2',
      iteration_index: 0,
      iteration_total: null,
    });
    const state = replay([roundStart('1', 0), roundStart('2', 1), again]);
    expect(state.nodes.tpl?.round).toEqual({
      index: 0,
      total: null,
      parentStepId: 'p2',
      running: ['s9'],
    });
  });

  it('stops the rounds still running when the run ends; main graph nodes have no round', () => {
    const state = replay([
      event('1', 'node.start', {
        node_id: 'it',
        node_type: 'iteration',
        step_id: 'p1',
        attempt: 1,
      }),
      roundStart('2', 0),
      roundStart('3', 1),
      event('4', 'run.error', {
        status: 'failed',
        code: 'TOOL_FAILED',
        message: '第 1 项：调用失败',
        retryable: false,
        node_id: 'it',
      }),
    ]);
    expect(state.nodes.tpl).toMatchObject({ status: 'cancelled', round: { running: [] } });
    expect(state.nodes.it?.status).toBe('cancelled');
    expect(state.nodes.it).not.toHaveProperty('round');
  });
});
