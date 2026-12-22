import { ElMessage } from 'element-plus';
import type { Ref } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  type CredentialOut,
  type CredentialRef,
  deleteCredential,
  type ProviderOut,
  setCredentialEnabled,
  testCredential,
} from '@/api/modelHub';
import type { ConfirmRequest } from '../shared/confirmRequest';
import { credentialStatusAt } from '../shared/options';
import { useBusy, useConfirmRequests } from '../shared/useConfirmRequests';

export interface ChildActionOptions {
  provider: () => ProviderOut;
  /** 改完以后（重新拉供应商列表） */
  changed: () => unknown;
  /** 抽屉里共用的确认框 */
  confirm: Ref<ConfirmRequest | undefined>;
}

function healthy(credential: CredentialOut): boolean {
  return credentialStatusAt(credential.status, credential.cooldown_until) === 'enabled';
}

/**
 * 凭据的行操作：测试（只用这把凭据，选一个本供应商的模型）、启用、停用、删除。
 * 「启用」对无效、额度用尽、冷却中的凭据同样有效（恢复），不确认；停用、删除先确认：
 * 它是这个供应商唯一正常的凭据时追加「供应商下的模型都将调用失败。」删除不查引用。
 */
export function useCredentialActions(options: ChildActionOptions) {
  const { t } = useI18n();
  const requests = useConfirmRequests();
  const testing = useBusy();
  const toggling = useBusy();

  function refOf(credential: CredentialOut): CredentialRef {
    return { providerId: options.provider().id, credentialId: credential.id };
  }

  function onlyHealthy(credential: CredentialOut): boolean {
    const others = options.provider().credentials.filter((item) => item.id !== credential.id);
    return healthy(credential) && !others.some(healthy);
  }

  function messageFor(credential: CredentialOut, key: string): string {
    const base = t(key);
    return onlyHealthy(credential)
      ? requests.sentences(base, t('models.confirm.lastHealthy'))
      : base;
  }

  /** 连不通时接口也返回 200：ok 为假，detail 是原因；测完状态可能变了，重新拉 */
  function test(credential: CredentialOut, modelId: string): Promise<void> {
    return testing.track(credential.id, async () => {
      const result = await testCredential(refOf(credential), modelId);
      if (result.ok) {
        ElMessage.success(t('models.list.testOk', { ms: Math.round(result.latency_ms) }));
      } else {
        ElMessage.error(result.detail);
      }
      await options.changed();
    });
  }

  function toggle(credential: CredentialOut): void {
    if (!healthy(credential)) {
      void toggling.track(credential.id, async () => {
        await setCredentialEnabled(refOf(credential), true);
        ElMessage.success(t('models.toast.enabled'));
        await options.changed();
      });
      return;
    }
    options.confirm.value = requests.disableRequest({
      name: credential.label,
      plain: messageFor(credential, 'models.confirm.credential'),
      action: () => setCredentialEnabled(refOf(credential), false),
      done: options.changed,
    });
  }

  function remove(credential: CredentialOut): void {
    options.confirm.value = requests.deleteRequest({
      name: credential.label,
      plain: messageFor(credential, 'models.confirm.deleteIrreversible'),
      action: () => deleteCredential(refOf(credential)),
      done: options.changed,
    });
  }

  return { testing: testing.busy, toggling: toggling.busy, test, toggle, remove };
}
