import { EMPTY_VALUE } from '@agent-platform/shared';
import { useI18n } from 'vue-i18n';
import type { UsageGroupRowOut } from '@/api/modelHubUsage';
import { userNameOf, useUserNames } from '@/composables/useUserNames';
import { useSessionStore } from '@/stores/session';
import { roundedMs } from './usageFormat';
import type { UsageDimension } from './usageQuery';

type MaybeId = string | null | undefined;

/**
 * 用量页的显示名：用途、用户（本人显示「我」，其余显示姓名，没查到时显示 id）、
 * 错误码文案、延迟，以及汇总表各行的名称。需在 setup 中调用。
 * 表格用 trackUsers 登记本页要显示的用户 id，姓名批量查回后自动刷新。
 */
export function useUsageLabels() {
  const { t, te } = useI18n();
  const session = useSessionStore();

  /** 空值是未标注（含上线前的历史流水）；不认识的取值原样显示 */
  function purposeLabel(value: string | null | undefined): string {
    if (!value) {
      return t('modelUsage.unlabeled');
    }
    const key = `modelUsage.purpose.${value}`;
    return te(key) ? t(key) : value;
  }

  /** 登记要显示姓名的用户 id（本人显示「我」，不查）；需在 setup 中调用 */
  function trackUsers(ids: () => readonly MaybeId[]): void {
    useUserNames(() => ids().filter((id) => id !== session.me?.user.id));
  }

  function userLabel(userId: MaybeId): string {
    if (!userId) {
      return EMPTY_VALUE;
    }
    return userId === session.me?.user.id ? t('modelUsage.me') : userNameOf(userId);
  }

  /** 错误码文案（errors.<CODE>，各领域的文案合并在一起）；没有时显示错误码本身 */
  function errorText(code: string | null | undefined): string {
    if (!code) {
      return '';
    }
    const key = `errors.${code}`;
    return te(key) ? t(key) : code;
  }

  function latencyText(ms: number | null | undefined): string {
    const rounded = roundedMs(ms);
    return rounded === null ? EMPTY_VALUE : t('modelUsage.latency', { n: rounded });
  }

  /** 汇总表的名称：key 为空显示「未标注」；label 为空时显示 key */
  function groupName(dimension: UsageDimension, row: Partial<UsageGroupRowOut>): string {
    const { key, label } = row;
    if (!key) {
      return t('modelUsage.unlabeled');
    }
    if (dimension === 'purpose') {
      return purposeLabel(key);
    }
    if (dimension === 'user') {
      return label || userLabel(key);
    }
    return label || key;
  }

  return { purposeLabel, userLabel, trackUsers, errorText, latencyText, groupName };
}
