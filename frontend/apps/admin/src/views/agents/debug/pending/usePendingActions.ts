import { problemCode, ProblemDetailError, problemExtensions } from '@agent-platform/api-client';
import { proxyRefs, ref, shallowRef } from 'vue';
import {
  type PendingItem,
  type PendingOut,
  submitConfirmations,
  submitHumanInput,
} from '@/api/agentRuns';
import { problemMessage, showProblem } from '@/api/problem';
import { i18n } from '@/plugins/i18n';
import type { InputValues } from '../inputForm';
import type { InputProblem } from '../useDebugSession';
import type { PendingHost } from '../useRunStream';

/**
 * 处理待处理项（admin-agent-v1.md 第 5.7 节），在 PendingList 的 setup 里调用（不要解构）。
 * - 提交成功：去掉这一项，剩下的以接口返回的 pending 为准；
 * - 409 PENDING_ITEM_NOT_FOUND、RUN_NOT_PAUSED（已超时或在别处处理过）、RUN_ALREADY_ENDED：
 *   卡片改成「已处理」，再按 GET /runs/{id} 同步一次；
 * - 400 HUMAN_INPUT_INVALID：错误给表单（有扩展成员 field 时标在那个字段下，否则写在表单顶部）；
 * - 其余错误按错误码提示。
 * 同一时间只提交一项，提交中别的卡片的按钮也不可点。
 */

const CLOSED_CODES: ReadonlySet<string> = new Set([
  'PENDING_ITEM_NOT_FOUND',
  'RUN_NOT_PAUSED',
  'RUN_ALREADY_ENDED',
]);
const INPUT_INVALID = 'HUMAN_INPUT_INVALID';

export interface PendingActions {
  /** 正在提交的项 */
  readonly busy: string | null;
  /** 409 以后改成「已处理」的项：从运行状态里去掉以后还留在原位 */
  readonly closed: ReadonlyMap<string, PendingItem>;
  /** 人工输入表单的 HUMAN_INPUT_INVALID，按 item_id */
  readonly problems: ReadonlyMap<string, InputProblem>;
  confirm(item: PendingItem, approved: boolean): Promise<void>;
  respond(item: PendingItem, actionId: string, values: InputValues): Promise<void>;
  /** 表单改了值：清掉这一项上次的 HUMAN_INPUT_INVALID */
  clearProblem(itemId: string): void;
}

function withEntry<V>(map: ReadonlyMap<string, V>, key: string, value: V): ReadonlyMap<string, V> {
  return new Map(map).set(key, value);
}

function withoutEntry<V>(map: ReadonlyMap<string, V>, key: string): ReadonlyMap<string, V> {
  if (!map.has(key)) {
    return map;
  }
  const next = new Map(map);
  next.delete(key);
  return next;
}

/**
 * HUMAN_INPUT_INVALID 标在哪：扩展成员 field 是表单里的字段时标在它下面（说明用 detail）；
 * 对不上字段时写在表单顶部，错误码文案后面接上 detail
 */
export function formProblemOf(error: unknown, item: PendingItem): InputProblem {
  const { field } = problemExtensions(error);
  const detail = error instanceof ProblemDetailError ? (error.problem.detail ?? '') : '';
  const text = problemMessage(error);
  const fields = item.kind === 'human_input' ? (item.form.fields ?? []) : [];
  if (typeof field === 'string' && fields.some((decl) => decl.name === field)) {
    return { field, message: detail || text };
  }
  const message =
    detail && detail !== text
      ? i18n.global.t('agentRuns.steps.errorWithMessage', { text, message: detail })
      : text;
  return { field: null, message };
}

export function usePendingActions(runId: () => string, host: () => PendingHost): PendingActions {
  const busy = ref<string | null>(null);
  const closed = shallowRef<ReadonlyMap<string, PendingItem>>(new Map());
  const problems = shallowRef<ReadonlyMap<string, InputProblem>>(new Map());

  function fail(item: PendingItem, error: unknown): void {
    const code = problemCode(error) ?? '';
    if (CLOSED_CODES.has(code)) {
      closed.value = withEntry(closed.value, item.item_id, item);
      host().dismissPending(item.item_id);
      void host().syncPending();
    } else if (code === INPUT_INVALID && item.kind === 'human_input') {
      problems.value = withEntry(problems.value, item.item_id, formProblemOf(error, item));
    } else {
      showProblem(error);
    }
  }

  async function submit(item: PendingItem, send: () => Promise<PendingOut>): Promise<void> {
    if (busy.value !== null) {
      return;
    }
    busy.value = item.item_id;
    problems.value = withoutEntry(problems.value, item.item_id);
    try {
      const { pending } = await send();
      host().dismissPending(item.item_id);
      host().replacePending(pending);
    } catch (error) {
      fail(item, error);
    } finally {
      busy.value = null;
    }
  }

  return proxyRefs({
    busy,
    closed,
    problems,
    confirm: (item: PendingItem, approved: boolean) =>
      submit(item, () => submitConfirmations(runId(), [{ item_id: item.item_id, approved }])),
    respond: (item: PendingItem, actionId: string, values: InputValues) =>
      submit(item, () =>
        submitHumanInput(runId(), { item_id: item.item_id, action_id: actionId, values }),
      ),
    clearProblem: (itemId: string) => {
      problems.value = withoutEntry(problems.value, itemId);
    },
  });
}
