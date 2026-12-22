import { ref, type Ref } from 'vue';
import { applyOp, type GraphOp, opField, touchedFields } from '../dsl/graph';
import type { Graph } from '../dsl/types';
import { type DraftState, markStale } from './draftState';
import { createHistory, type HistoryStep } from './history';
import { issueKey } from './issues';

/**
 * 本地修改（admin-agent-v1.md 第 3.2、4.7 节）：apply、撤销、重做都换一张新图、进历史、
 * 记下改过的字段，再交给 onChange 安排自动保存。只读时一律忽略。
 */
export interface DraftChanges {
  readonly canUndo: Readonly<Ref<boolean>>;
  readonly canRedo: Readonly<Ref<boolean>>;
  apply(op: GraphOp): void;
  undo(): void;
  redo(): void;
  /** 换上服务端的草稿以后清空历史 */
  clearHistory(): void;
}

export interface DraftChangesOptions {
  readonly readonly: Readonly<Ref<boolean>>;
  /** 有了一次修改：安排自动保存 */
  onChange(): void;
}

export function createDraftChanges(state: DraftState, options: DraftChangesOptions): DraftChanges {
  const history = createHistory();
  const canUndo = ref(false);
  const canRedo = ref(false);

  function sync(): void {
    canUndo.value = history.canUndo();
    canRedo.value = history.canRedo();
  }

  /** 现在能改的图；只读、还没加载完时为 null */
  function editable(): Graph | null {
    return options.readonly.value ? null : state.graph.value;
  }

  function commit(next: Graph, fields: readonly string[]): void {
    state.graph.value = next;
    state.edits.value += 1;
    markStale(state, fields);
    // 有没存上的修改：工具栏显示「保存中」，失败过的这时也会自动再试
    state.saveStatus.value = 'saving';
    sync();
    options.onChange();
  }

  function apply(op: GraphOp): void {
    const current = editable();
    const next = current ? applyOp(current, op) : current;
    if (!current || !next || next === current) {
      return;
    }
    const field = opField(op);
    const merge = field ? issueKey(field.nodeId, field.path) : null;
    const fields = touchedFields(current, op).map((item) => issueKey(item.nodeId, item.path));
    history.record(current, { merge, fields }, Date.now());
    commit(next, fields);
  }

  function step(move: (current: Graph) => HistoryStep | null): void {
    const current = editable();
    const target = current ? move(current) : null;
    if (target) {
      commit(target.graph, target.fields);
    }
  }

  return {
    canUndo,
    canRedo,
    apply,
    undo: () => step(history.undo),
    redo: () => step(history.redo),
    clearHistory: () => {
      history.clear();
      sync();
    },
  };
}
