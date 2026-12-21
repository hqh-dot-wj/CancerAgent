import { problemCode } from '@agent-platform/api-client';
import { ElMessage } from 'element-plus';
import { type Ref, ref, type ShallowRef, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  type EvalRunBriefOut,
  getEvalRun,
  listEvalRuns,
  submitEvalRun,
} from '@/api/knowledgeRetrieval';
import { showProblem } from '@/api/problem';
import { type CursorList, useCursorList } from '@/composables/useCursorList';
import { useInterval } from '@/composables/useInterval';
import { isActiveRun, runErrorText } from './evalFormat';

/** 评测作业未结束时每 3 秒查一次（docs/design/admin-knowledge-v1.md 第 0 节） */
export const POLL_MS = 3000;

const EVAL_RUN_ACTIVE = 'EVAL_RUN_ACTIVE';
const EVAL_RUN_NOT_FOUND = 'EVAL_RUN_NOT_FOUND';

export interface EvalRuns {
  /** 作业历史，最近的在前 */
  list: CursorList<EvalRunBriefOut>;
  /** 最近一次成功的作业（取自第一页），读数用它 */
  latest: Readonly<Ref<EvalRunBriefOut | undefined>>;
  /** 未结束的作业：有它时不能再提交，并且轮询 */
  active: Readonly<Ref<EvalRunBriefOut | undefined>>;
  /** 第一页已经加载过 */
  loaded: Readonly<Ref<boolean>>;
  submitting: Readonly<Ref<boolean>>;
  submit(): Promise<void>;
}

interface PollerDeps {
  kbId: () => string;
  list: CursorList<EvalRunBriefOut>;
  active: ShallowRef<EvalRunBriefOut | undefined>;
  onFailed(run: EvalRunBriefOut): void;
}

/** 查一次未结束的作业：还没结束就更新状态；结束了就清掉、刷新列表，失败时提示原因 */
function activePoller(deps: PollerDeps): () => Promise<void> {
  const { kbId, list, active } = deps;

  async function settle(run: EvalRunBriefOut): Promise<void> {
    active.value = undefined;
    if (run.status === 'failed') {
      deps.onFailed(run);
    }
    await list.reset();
  }

  return async () => {
    const current = active.value;
    if (!current) {
      return;
    }
    try {
      const run = await getEvalRun(kbId(), current.id);
      if (active.value?.id !== current.id) {
        return;
      }
      if (isActiveRun(run.status)) {
        active.value = run;
        return;
      }
      await settle(run);
    } catch (error) {
      // 作业被清理掉了（只保留最近 20 个）：不再轮询它
      if (problemCode(error) !== EVAL_RUN_NOT_FOUND) {
        throw error;
      }
      active.value = undefined;
      await list.reset();
    }
  };
}

/**
 * 评测作业：历史列表、最近一次成功的读数、提交与轮询。
 * 轮询只在 visible 为真（页签正显示）时进行，页面隐藏时由 useInterval 暂停；作业结束后刷新列表。
 */
export function useEvalRuns(kbId: () => string, visible: Readonly<Ref<boolean>>): EvalRuns {
  const { t, te } = useI18n();
  const latest = shallowRef<EvalRunBriefOut>();
  const active = shallowRef<EvalRunBriefOut>();
  const loaded = ref(false);
  const submitting = ref(false);

  function track(items: readonly EvalRunBriefOut[]): void {
    latest.value = items.find((run) => run.status === 'succeeded');
    active.value = items.find((run) => isActiveRun(run.status));
    loaded.value = true;
  }

  const list = useCursorList(async (cursor) => {
    const page = await listEvalRuns(kbId(), cursor);
    if (cursor === undefined) {
      track(page.items);
    }
    return page;
  });

  const poll = activePoller({
    kbId,
    list,
    active,
    onFailed: (run) => ElMessage.error(runErrorText(run.error_code, { t, te })),
  });
  useInterval(poll, POLL_MS, { active: () => visible.value && active.value !== undefined });

  async function submit(): Promise<void> {
    submitting.value = true;
    try {
      active.value = await submitEvalRun(kbId());
      void list.reset();
    } catch (error) {
      showProblem(error);
      if (problemCode(error) === EVAL_RUN_ACTIVE) {
        void list.reset();
      }
    } finally {
      submitting.value = false;
    }
  }

  return { list, latest, active, loaded, submitting, submit };
}
