import { EMPTY_VALUE } from '@agent-platform/shared';
import { useI18n } from 'vue-i18n';
import type { UsageGroupRowOut } from '@/api/modelHubUsage';
import { useSessionStore } from '@/stores/session';
import { roundedMs } from './usageFormat';
import type { UsageDimension } from './usageQuery';

/**
 * 用量页的显示名：用途、用户（本人显示「我」，其余显示 id，等按 id 查名的接口上线后换成姓名）、
 * 错误码文案、延迟，以及汇总表各行的名称。需在 setup 中调用。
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

  function userLabel(userId: string | null | undefined): string {
    if (!userId) {
      return EMPTY_VALUE;
    }
    return userId === session.me?.user.id ? t('modelUsage.me') : userId;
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
    if (dimension === 'user' && key === session.me?.user.id) {
      return t('modelUsage.me');
    }
    return label || key;
  }

  return { purposeLabel, userLabel, errorText, latencyText, groupName };
}
