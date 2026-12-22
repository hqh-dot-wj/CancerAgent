import { ElMessage } from 'element-plus';
import { useI18n } from 'vue-i18n';
import {
  checkEndpoint,
  deleteEndpoint,
  type EndpointOut,
  type EndpointRef,
  setEndpointEnabled,
} from '@/api/modelHub';
import { useBusy, useConfirmRequests } from '../shared/useConfirmRequests';
import type { ChildActionOptions } from './useCredentialActions';

/**
 * 节点的行操作：检查（GET {base_url}/models，失败时节点置为异常）、启用、停用、删除。
 * 启用不确认；停用、删除先确认。
 */
export function useEndpointActions(options: ChildActionOptions) {
  const { t } = useI18n();
  const requests = useConfirmRequests();
  const checking = useBusy();
  const toggling = useBusy();

  function refOf(endpoint: EndpointOut): EndpointRef {
    return { providerId: options.provider().id, endpointId: endpoint.id };
  }

  function check(endpoint: EndpointOut): Promise<void> {
    return checking.track(endpoint.id, async () => {
      const result = await checkEndpoint(refOf(endpoint));
      if (result.status === 'unhealthy' || result.last_error) {
        ElMessage.error(result.last_error || t('models.providers.endpoints.checkFailed'));
      } else {
        const ms = Math.round(result.last_latency_ms ?? 0);
        ElMessage.success(t('models.providers.endpoints.checkOk', { ms }));
      }
      await options.changed();
    });
  }

  function toggle(endpoint: EndpointOut): void {
    if (endpoint.status === 'disabled') {
      void toggling.track(endpoint.id, async () => {
        await setEndpointEnabled(refOf(endpoint), true);
        ElMessage.success(t('models.toast.enabled'));
        await options.changed();
      });
      return;
    }
    options.confirm.value = requests.disableRequest({
      name: endpoint.name,
      plain: t('models.confirm.endpoint'),
      action: () => setEndpointEnabled(refOf(endpoint), false),
      done: options.changed,
    });
  }

  function remove(endpoint: EndpointOut): void {
    options.confirm.value = requests.deleteRequest({
      name: endpoint.name,
      action: () => deleteEndpoint(refOf(endpoint)),
      done: options.changed,
    });
  }

  return { checking: checking.busy, toggling: toggling.busy, check, toggle, remove };
}
