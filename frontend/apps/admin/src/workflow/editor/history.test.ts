import { describe, expect, it } from 'vitest';
import type { Graph } from '../dsl/types';
import { createHistory, HISTORY_LIMIT, type HistoryEdit, MERGE_WINDOW_MS } from './history';

/** 用 revision 区分不同的图；history 只存引用，不看内容 */
function graph(revision: number): Graph {
  return { revision } as unknown as Graph;
}

/** 改一个字段：按它合并，灰显的也是它 */
function field(key: string): HistoryEdit {
  return { merge: key, fields: [key] };
}

/** 结构操作：不合并，灰显牵动的节点 */
function structural(...fields: string[]): HistoryEdit {
  return { merge: null, fields };
}

describe('createHistory', () => {
  it('undoes and redoes whole graphs with the fields each step changed', () => {
    const history = createHistory();
    history.record(graph(0), field('a'), 0);
    history.record(graph(1), structural('agent:'), MERGE_WINDOW_MS * 2);
    expect(history.canUndo()).toBe(true);
    expect(history.canRedo()).toBe(false);

    expect(history.undo(graph(2))).toEqual({ graph: graph(1), fields: ['agent:'] });
    expect(history.undo(graph(1))).toEqual({ graph: graph(0), fields: ['a'] });
    expect(history.undo(graph(0))).toBeNull();
    expect(history.canRedo()).toBe(true);

    expect(history.redo(graph(0))).toEqual({ graph: graph(1), fields: ['a'] });
    expect(history.redo(graph(1))).toEqual({ graph: graph(2), fields: ['agent:'] });
    expect(history.redo(graph(2))).toBeNull();
  });

  it('merges quick edits of the same field into one step', () => {
    const history = createHistory();
    history.record(graph(0), field('prompt'), 0);
    history.record(graph(1), field('prompt'), MERGE_WINDOW_MS - 1);
    history.record(graph(2), field('prompt'), MERGE_WINDOW_MS * 2 - 2);
    expect(history.undo(graph(3))?.graph).toEqual(graph(0));
    expect(history.canUndo()).toBe(false);
  });

  it('undoing a merged step reports the fields of every edit in it', () => {
    const history = createHistory();
    history.record(graph(0), field('skills'), 0);
    // 同一个字段，这次另外换了运行框架
    history.record(graph(1), { merge: 'skills', fields: ['skills', 'harness'] }, 1);
    history.record(graph(2), field('skills'), 2);
    expect(history.undo(graph(3))).toEqual({ graph: graph(0), fields: ['skills', 'harness'] });
    expect(history.redo(graph(0))).toEqual({ graph: graph(3), fields: ['skills', 'harness'] });
    expect(history.canUndo()).toBe(true);
  });

  it('starts a new step after a pause, another field, a drag or a structural change', () => {
    const history = createHistory();
    history.record(graph(0), field('prompt'), 0);
    history.record(graph(1), field('prompt'), MERGE_WINDOW_MS);
    history.record(graph(2), field('query'), MERGE_WINDOW_MS + 1);
    // 一次拖动、一次连线：各一步，即使紧挨着
    history.record(graph(3), structural(), MERGE_WINDOW_MS + 2);
    history.record(graph(4), structural('start:', 'agent:'), MERGE_WINDOW_MS + 2);
    // 结构操作之后再改同一个字段，也另起一步
    history.record(graph(5), field('query'), MERGE_WINDOW_MS + 3);
    const undone = [5, 4, 3, 2, 1, 0].map((revision) => history.undo(graph(revision + 1))?.graph);
    expect(undone).toEqual([graph(5), graph(4), graph(3), graph(2), graph(1), graph(0)]);
  });

  it('starts a new step after undo, and drops redo after a new edit', () => {
    const history = createHistory();
    history.record(graph(0), field('prompt'), 0);
    history.undo(graph(1));
    history.record(graph(0), field('prompt'), 1);
    history.record(graph(5), field('prompt'), 2);
    expect(history.canRedo()).toBe(false);
    expect(history.undo(graph(6))?.graph).toEqual(graph(0));
  });

  it('keeps at most the limit of steps and clears', () => {
    const history = createHistory();
    for (let step = 0; step <= HISTORY_LIMIT; step += 1) {
      history.record(graph(step), structural(), step);
    }
    let undone = 0;
    while (history.undo(graph(-1))) {
      undone += 1;
    }
    expect(undone).toBe(HISTORY_LIMIT);

    history.record(graph(0), structural(), 0);
    history.clear();
    expect(history.canUndo()).toBe(false);
    expect(history.canRedo()).toBe(false);
  });
});
