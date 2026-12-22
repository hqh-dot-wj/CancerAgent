import type { PendingItem, RunState, RunStatus } from './types';

/**
 * 待处理项的归并（admin-agent-v1.md 第 5.7、17 节）。
 * 事件流只会加（tool.confirm_required、human_input.required）和整批清掉（恢复后的第一条别的事件、终止事件）：
 * 引擎存好状态以后才把一次暂停的待处理项一起发出，恢复以后才会有下一批，所以一批在流里是连着的。
 * 处理掉其中几项、运行还停着时流里没有事件，要靠接口：提交后返回的 pending、GET /runs/{id} 的 pending。
 * 重新订阅（刷新、从历史里点开、重新连接）时流从头重放，已经处理过的项会再来一遍，接口的结果可能比重放先到，
 * 也可能后到，这里两种顺序都要得到同样的结果。
 */

const FINAL_STATUSES: ReadonlySet<RunStatus> = new Set<RunStatus>([
  'succeeded',
  'failed',
  'cancelled',
  'interrupted',
]);

/** 终态之后不再回到运行中、已暂停 */
export function isFinal(status: RunStatus): boolean {
  return FINAL_STATUSES.has(status);
}

function withId(ids: ReadonlySet<string>, id: string): ReadonlySet<string> {
  return ids.has(id) ? ids : new Set(ids).add(id);
}

/** 接口给的那一批流里一项都还没到：这时流里的恢复是更早那几批的，不清掉它 */
function awaitsServerBatch(state: RunState): boolean {
  const batch = state.serverItems;
  return batch !== null && ![...batch].some((id) => state.seenItems.has(id));
}

/** 事件流里到了一项：按 item_id 去重；处理过的、不在接口给的这一批里的不加 */
export function addPending(state: RunState, item: PendingItem): RunState {
  if (isFinal(state.status)) {
    return state;
  }
  const id = item.item_id;
  const seen = { ...state, seenItems: withId(state.seenItems, id) };
  if (state.handledItems.has(id) || (state.serverItems !== null && !state.serverItems.has(id))) {
    return seen;
  }
  const known = state.pending.some((pending) => pending.item_id === id);
  return { ...seen, pending: known ? state.pending : [...state.pending, item], status: 'paused' };
}

/** 收到暂停以外的事件：停着的运行已经恢复，这一批整个清掉 */
export function resumed(state: RunState): RunState {
  if (state.status !== 'paused' || awaitsServerBatch(state)) {
    return state;
  }
  return { ...state, status: 'running', pending: [], serverItems: null };
}

/** 终止事件：没有可处理的了 */
export function endPending(state: RunState): RunState {
  return { ...state, pending: [], serverItems: null };
}

/**
 * 接口给的、还没处理的待处理项（提交后的响应、GET /runs/{id}）。不是事件，调用方在拿到结果时调。
 * - 为空时什么也不做：运行已经恢复（或没在暂停），流里的恢复事件会清掉本地的；恢复后的事件可能比
 *   响应先到，那时流里新一批的项不能被清掉。自己刚处理掉的那一项用 dismissPending 去掉；
 * - 不为空时以它为准：本地多出来的项记为处理过的；流里这一批恢复之前，再到的不在其中的项都不加；
 * - 流已经过了这一批（其中的项到过、又被恢复清掉了），这份结果是旧的，不用。
 */
export function replacePending(state: RunState, items: readonly PendingItem[]): RunState {
  if (isFinal(state.status)) {
    return state;
  }
  const local = new Set(state.pending.map((pending) => pending.item_id));
  const live = items.filter((item) => !state.handledItems.has(item.item_id));
  const passed = live.some((item) => state.seenItems.has(item.item_id) && !local.has(item.item_id));
  if (live.length === 0 || passed) {
    return state;
  }
  const ids = new Set(live.map((item) => item.item_id));
  const dropped = state.pending.filter((pending) => !ids.has(pending.item_id));
  return {
    ...state,
    status: 'paused',
    pending: live,
    serverItems: ids,
    handledItems:
      dropped.length === 0
        ? state.handledItems
        : new Set([...state.handledItems, ...dropped.map((pending) => pending.item_id)]),
  };
}

/**
 * 这一项已经处理掉了（自己提交成功、接口说它已经不在了），从本地去掉，重放到它时也不再加回来。
 * 去掉以后一项都不剩，说明运行已经恢复。
 */
export function dismissPending(state: RunState, itemId: string): RunState {
  const pending = state.pending.filter((item) => item.item_id !== itemId);
  let serverItems = state.serverItems;
  if (serverItems?.has(itemId)) {
    const rest = new Set(serverItems);
    rest.delete(itemId);
    serverItems = rest.size > 0 ? rest : null;
  }
  return {
    ...state,
    pending,
    serverItems,
    handledItems: withId(state.handledItems, itemId),
    status: state.status === 'paused' && pending.length === 0 ? 'running' : state.status,
  };
}
