import { ElMessage } from 'element-plus';
import { shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  deleteProvider,
  listProviderReferences,
  type ProviderOut,
  setProviderEnabled,
} from '@/api/modelHub';
import type { ConfirmRequest } from '../shared/confirmRequest';
import { useBusy, useConfirmRequests } from '../shared/useConfirmRequests';

/**
 * 供应商的行操作：启用（不确认）、停用、删除。供应商的引用就是名下的模型：
 * 停用时写明「名下 N 个模型都将不能调用。」；删除时有模型就不给删，没有时写明
 * 会一并删掉的凭据和节点（外键级联）。
 */
export function useProviderActions(reload: () => Promise<void>) {
  const { t } = useI18n();
  const requests = useConfirmRequests();
  const confirm = shallowRef<ConfirmRequest>();
  const toggling = useBusy();

  function cascadeText(provider: ProviderOut): string {
    const parts = [
      [provider.credentials.length, 'credential'],
      [provider.endpoints.length, 'endpoint'],
    ] as const;
    const shown = parts.filter(([n]) => n > 0).map(([n, unit]) => requests.countText(unit, n));
    const base = t('models.confirm.deleteIrreversible');
    if (shown.length === 0) {
      return base;
    }
    return requests.sentences(base, t('models.confirm.cascade', { parts: requests.joined(shown) }));
  }

  function toggle(provider: ProviderOut): void {
    if (provider.status === 'disabled') {
      void toggling.track(provider.id, async () => {
        await setProviderEnabled(provider.id, true);
        ElMessage.success(t('models.toast.enabled'));
        await reload();
      });
      return;
    }
    confirm.value = requests.disableRequest({
      name: provider.name,
      references: (signal) => listProviderReferences(provider.id, signal),
      inUse: (models) => t('models.confirm.providerModels', { models }),
      plain: t('models.confirm.disablePlain'),
      action: () => setProviderEnabled(provider.id, false),
      done: reload,
    });
  }

  function remove(provider: ProviderOut): void {
    confirm.value = requests.deleteRequest({
      name: provider.name,
      references: (signal) => listProviderReferences(provider.id, signal),
      plain: cascadeText(provider),
      action: () => deleteProvider(provider.id),
      done: reload,
    });
  }

  return { confirm, toggling: toggling.busy, toggle, remove };
}
