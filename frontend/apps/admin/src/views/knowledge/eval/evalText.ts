import { EMPTY_VALUE } from '@agent-platform/shared';
import { type MaybeRefOrGetter, toValue } from 'vue';
import { useI18n } from 'vue-i18n';
import type { EvalRunBriefOut } from '@/api/knowledgeRetrieval';
import { useUserNames } from '@/composables/useUserNames';
import { useSessionStore } from '@/stores/session';
import { runDuration } from './evalFormat';

type MaybeId = string | null | undefined;

/**
 * 只存了用户 id 的地方（提交人、创建人）显示姓名：本人显示「我」，其余经 useUserNames 批量查，
 * 查不到时显示 id。ids 变化时自动登记要查的 id（本人不查）。
 */
export function usePersonName(ids: MaybeRefOrGetter<readonly MaybeId[]>) {
  const { t } = useI18n();
  const session = useSessionStore();
  const meId = (): string | undefined => session.me?.user.id;
  const { nameOf } = useUserNames(() => toValue(ids).filter((id) => id !== meId()));

  return (id: MaybeId): string => {
    if (!id) {
      return EMPTY_VALUE;
    }
    return id === meId() ? t('kbRetrieval.runs.me') : nameOf(id);
  };
}

/** 作业耗时的文字：「12.3 秒」「2 分 5 秒」；没开始或没结束时为占位符 */
export function useDurationText() {
  const { t } = useI18n();
  return (run: Partial<Pick<EvalRunBriefOut, 'started_at' | 'finished_at'>>): string => {
    const duration = runDuration(run);
    if (!duration) {
      return EMPTY_VALUE;
    }
    return duration.minutes > 0
      ? t('kbRetrieval.runs.minutes', { m: duration.minutes, s: duration.seconds })
      : t('kbRetrieval.runs.seconds', { n: duration.seconds });
  };
}
