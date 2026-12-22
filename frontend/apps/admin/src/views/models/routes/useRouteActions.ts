import { ElMessage } from 'element-plus';
import { shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  deleteRoute,
  listRouteReferences,
  type ModelRouteOut,
  setRouteEnabled,
  testRoute,
} from '@/api/modelHub';
import type { ConfirmRequest } from '../shared/confirmRequest';
import { useBusy, useConfirmRequests } from '../shared/useConfirmRequests';

/**
 * 路由的行操作（都要 model.manage）：测试、启用、停用、删除。
 * 测试走完整规划（允许备用），结果写明实际落到哪个模型；停用、删除先拉引用。
 */
export function useRouteActions(options: {
  reload: () => Promise<void>;
  modelLabel: (modelId: string) => string;
}) {
  const { t } = useI18n();
  const requests = useConfirmRequests();
  const confirm = shallowRef<ConfirmRequest>();
  const testing = useBusy();
  const toggling = useBusy();

  function test(route: ModelRouteOut): Promise<void> {
    return testing.track(route.id, async () => {
      const result = await testRoute(route.id);
      if (!result.ok) {
        ElMessage.error(result.detail);
        return;
      }
      const model = options.modelLabel(result.served_model_id || result.model_id);
      ElMessage.success(t('models.routes.testOk', { model, ms: Math.round(result.latency_ms) }));
    });
  }

  function toggle(route: ModelRouteOut): void {
    if (route.status === 'disabled') {
      void toggling.track(route.id, async () => {
        await setRouteEnabled(route.id, true);
        ElMessage.success(t('models.toast.enabled'));
        await options.reload();
      });
      return;
    }
    confirm.value = requests.disableRequest({
      name: route.alias,
      references: (signal) => listRouteReferences(route.id, signal),
      inUse: (refs) => t('models.confirm.routeInUse', { refs }),
      plain: t('models.confirm.disablePlain'),
      action: () => setRouteEnabled(route.id, false),
      done: options.reload,
    });
  }

  function remove(route: ModelRouteOut): void {
    confirm.value = requests.deleteRequest({
      name: route.alias,
      references: (signal) => listRouteReferences(route.id, signal),
      action: () => deleteRoute(route.id),
      done: options.reload,
    });
  }

  return { confirm, testing: testing.busy, toggling: toggling.busy, test, toggle, remove };
}
