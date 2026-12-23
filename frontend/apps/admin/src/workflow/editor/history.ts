import type { Graph } from '../dsl/types';

/**
 * 撤销重做（admin-agent-v1.md 第 4.7 节）：存整张图的快照。不可变更新让没改的节点共用同一个对象，
 * 50 步的内存可以接受。不依赖 Vue，草稿编辑器把 canUndo、canRedo 同步到自己的 ref 上。
 *
 * - 面板、表单里同一个字段连续修改（两次之间不到 1 秒）合成一步，免得输入框每敲一个字一步；
 * - 结构操作（新建、删除、连线、复制、整理）、一次拖动（拖动结束时一个操作）不合并，每次一步；
 * - 撤销、重做以后重新计合并，接着输入另起一步。
 */

/** 最多能撤销几步 */
export const HISTORY_LIMIT = 50;
/** 同一字段两次修改间隔不到它时合成一步（第 4.7 节：停顿 1 秒后结束） */
export const MERGE_WINDOW_MS = 1000;

/** 记一次修改 */
export interface HistoryEdit {
  /** 合并用的键：改的字段（issueKey）；结构操作为 null，不合并 */
  readonly merge: string | null;
  /** 这次改动的字段（issueKey），撤销、重做时它们的问题同样先灰显 */
  readonly fields: readonly string[];
}

/** 撤销或重做一步：要换上的图，以及这一步改过的字段 */
export interface HistoryStep {
  readonly graph: Graph;
  readonly fields: readonly string[];
}

export interface GraphHistory {
  /** 记一次修改：before 是改之前的图；清掉能重做的步骤 */
  record(before: Graph, edit: HistoryEdit, now: number): void;
  /** 撤销：current 是当前的图；没有能撤销的为 null */
  undo(current: Graph): HistoryStep | null;
  /** 重做：current 是当前的图；没有能重做的为 null */
  redo(current: Graph): HistoryStep | null;
  /** 重新加载、用历史版本覆盖草稿以后清空 */
  clear(): void;
  canUndo(): boolean;
  canRedo(): boolean;
}

interface LastEdit {
  readonly merge: string;
  readonly at: number;
}

export function createHistory(
  limit: number = HISTORY_LIMIT,
  mergeWindow: number = MERGE_WINDOW_MS,
): GraphHistory {
  // 栈顶在数组末尾；每项是那一步之前的图和那一步改的字段
  const past: HistoryStep[] = [];
  const future: HistoryStep[] = [];
  let last: LastEdit | null = null;

  function push(step: HistoryStep): void {
    past.push(step);
    if (past.length > limit) {
      past.shift();
    }
  }

  function record(before: Graph, edit: HistoryEdit, now: number): void {
    future.length = 0;
    const { merge } = edit;
    const merged = merge !== null && last?.merge === merge && now - last.at < mergeWindow;
    const top = merged ? past.pop() : undefined;
    // 合进来的修改可能多改了别的字段（选第一个技能时的 harness），撤销这一步时要一起灰显
    push(
      top
        ? { graph: top.graph, fields: [...new Set([...top.fields, ...edit.fields])] }
        : { graph: before, fields: edit.fields },
    );
    last = merge === null ? null : { merge, at: now };
  }

  function move(from: HistoryStep[], to: HistoryStep[], current: Graph): HistoryStep | null {
    const step = from.pop();
    if (!step) {
      return null;
    }
    to.push({ graph: current, fields: step.fields });
    last = null;
    return step;
  }

  return {
    record,
    undo: (current) => move(past, future, current),
    redo: (current) => move(future, past, current),
    clear: () => {
      past.length = 0;
      future.length = 0;
      last = null;
    },
    canUndo: () => past.length > 0,
    canRedo: () => future.length > 0,
  };
}
