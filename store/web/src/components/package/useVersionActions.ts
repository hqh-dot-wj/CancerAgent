import { ElMessage } from 'element-plus';
import { useI18n } from 'vue-i18n';
import { restoreVersion, withdrawVersion } from '@/api/packages';
import type { VersionRef } from '@/api/types';
import { confirmThenRun } from '@/components/common/confirm';

/**
 * 撤回、恢复一个版本：先确认，写明后果；提交以后调 onChanged 重新加载。
 * 两个都要等新的元数据发布出去才生效，这期间状态显示「撤回中」「恢复中」。
 */
export function useVersionActions(onChanged: () => Promise<unknown>) {
  const { t } = useI18n();

  /** 失败时也重新加载：多半是状态已经变了 */
  async function apply(submitted: Promise<unknown>, doneKey: string): Promise<void> {
    try {
      await submitted;
      ElMessage.success(t(doneKey));
    } finally {
      await onChanged();
    }
  }

  function withdraw(ref: VersionRef): Promise<void> {
    const options = {
      title: t('packages.withdraw.title', { version: ref.version }),
      message: t('packages.withdraw.warning'),
      confirmText: t('packages.withdraw.action'),
      danger: true,
    };
    return confirmThenRun(options, () => apply(withdrawVersion(ref), 'packages.withdraw.done'));
  }

  function restore(ref: VersionRef): Promise<void> {
    const options = {
      title: t('packages.restore.title', { version: ref.version }),
      message: t('packages.restore.warning'),
      confirmText: t('packages.restore.action'),
    };
    return confirmThenRun(options, () => apply(restoreVersion(ref), 'packages.restore.done'));
  }

  return { withdraw, restore };
}
