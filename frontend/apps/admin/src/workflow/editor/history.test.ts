import { describe, expect, it } from 'vitest';
import type { Graph } from '../dsl/types';
import { createHistory, HISTORY_LIMIT, MERGE_WINDOW_MS } from './history';

/** 用 revision 区分不同的图；history 只存引用，不看内容 */
function graph(revision: number): Graph {
  return { revision } as unknown as Graph;
}

describe('createHistory', () => {
  it('undoes and redoes whole graphs', () => {
    const history = createHistory();
    history.record(graph(0), 'a', 0);
    history.record(graph(1), null, MERGE_WINDOW_MS * 2);
    expect(history.canUndo()).toBe(true);
    expect(history.canRedo()).toBe(false);

    expect(history.undo(graph(2))).toEqual({ graph: graph(1), field: null });
    expect(history.undo(graph(1))).toEqual({ graph: graph(0), field: 'a' });
    expect(history.undo(graph(0))).toBeNull();
    expect(history.canRedo()).toBe(true);

    expect(history.redo(graph(0))).toEqual({ graph: graph(1), field: 'a' });
    expect(history.redo(graph(1))).toEqual({ graph: graph(2), field: null });
    expect(history.redo(graph(2))).toBeNull();
  });

  it('merges quick edits of the same field into one step', () => {
    const history = createHistory();
    history.record(graph(0), 'prompt', 0);
    history.record(graph(1), 'prompt', MERGE_WINDOW_MS - 1);
    history.record(graph(2), 'prompt', MERGE_WINDOW_MS * 2 - 2);
    expect(history.undo(graph(3))?.graph).toEqual(graph(0));
    expect(history.canUndo()).toBe(false);
  });

  it('starts a new step after a pause, another field or a structural change', () => {
    const history = createHistory();
    history.record(graph(0), 'prompt', 0);
    history.record(graph(1), 'prompt', MERGE_WINDOW_MS);
    history.record(graph(2), 'query', MERGE_WINDOW_MS + 1);
    history.record(graph(3), null, MERGE_WINDOW_MS + 2);
    history.record(graph(4), null, MERGE_WINDOW_MS + 2);
    const undone = [4, 3, 2, 1, 0].map((revision) => history.undo(graph(revision + 1))?.graph);
    expect(undone).toEqual([graph(4), graph(3), graph(2), graph(1), graph(0)]);
  });

  it('starts a new step after undo, and drops redo after a new edit', () => {
    const history = createHistory();
    history.record(graph(0), 'prompt', 0);
    history.undo(graph(1));
    history.record(graph(0), 'prompt', 1);
    history.record(graph(5), 'prompt', 2);
    expect(history.canRedo()).toBe(false);
    expect(history.undo(graph(6))?.graph).toEqual(graph(0));
  });

  it('keeps at most the limit of steps and clears', () => {
    const history = createHistory();
    for (let step = 0; step <= HISTORY_LIMIT; step += 1) {
      history.record(graph(step), null, step);
    }
    let undone = 0;
    while (history.undo(graph(-1))) {
      undone += 1;
    }
    expect(undone).toBe(HISTORY_LIMIT);

    history.record(graph(0), null, 0);
    history.clear();
    expect(history.canUndo()).toBe(false);
    expect(history.canRedo()).toBe(false);
  });
});
