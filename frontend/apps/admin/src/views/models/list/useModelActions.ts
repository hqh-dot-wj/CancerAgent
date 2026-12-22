import { ElMessage } from 'element-plus';
import { shallowReactive, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  type ConnectivityTestOut,
  deleteModel,
  listModelReferences,
  type ModelOut,
  setModelEnabled,
  testModel,
} from '@/api/modelHub';
import type { ConfirmRequest } from '../shared/confirmRequest';
import { useBusy, useConfirmRequests } from '../shared/useConfirmRequests';

/**
 * 模型列表的行操作（都要 model.manage）：测试连通、启用、停用、删除。
 * 停用、删除先拉引用（ActionConfirmDialog）；启用直接执行。
 * 测试结果记在本页会话里（lastTests），详情抽屉显示最近一次，不落库。
 */
export function useModelActions(reload: () => Promise<void>) {
  const { t } = useI18n();
  const requests = useConfirmRequests();
  const confirm = shallowRef<ConfirmRequest>();
  const testing = useBusy();
  const toggling = useBusy();
  const lastTests = shallowReactive(new Map<string, ConnectivityTestOut>());

  /** 连不通时接口也返回 200：ok 为假，detail 是原因 */
  function test(model: ModelOut): Promise<void> {
    return testing.track(model.id, async () => {
      const result = await testModel(model.id);
      lastTests.set(model.id, result);
      if (result.ok) {
        ElMessage.success(t('models.list.testOk', { ms: Math.round(result.latency_ms) }));
      } else {
        ElMessage.error(result.detail);
      }
    });
  }

  function enable(model: ModelOut): Promise<void> {
    return toggling.track(model.id, async () => {
      await setModelEnabled(model.id, true);
      ElMessage.success(t('models.toast.enabled'));
      await reload();
    });
  }

  function toggle(model: ModelOut): void {
    if (model.status === 'disabled') {
      void enable(model);
      return;
    }
    confirm.value = requests.disableRequest({
      name: model.display_name,
      references: (signal) => listModelReferences(model.id, signal),
      inUse: (refs) => t('models.confirm.modelInUse', { refs }),
      plain: t('models.confirm.disablePlain'),
      action: () => setModelEnabled(model.id, false),
      done: reload,
    });
  }

  function remove(model: ModelOut): void {
    confirm.value = requests.deleteRequest({
      name: model.display_name,
      references: (signal) => listModelReferences(model.id, signal),
      action: () => deleteModel(model.id),
      done: reload,
    });
  }

  return {
    confirm,
    testing: testing.busy,
    toggling: toggling.busy,
    lastTests,
    test,
    toggle,
    remove,
  };
}
