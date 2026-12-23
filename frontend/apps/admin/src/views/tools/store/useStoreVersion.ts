import { shallowRef, watch } from 'vue';
import { getStoreVersion, type StoreVersionOut } from '@/api/store';
import { useLatestLoad } from '@/composables/useLatestLoad';

/**
 * 选中的那个版本：权限摘要、装不了的原因、和当前安装相比的变化（store-v1.md 7.7）。包详情的侧栏、
 * 安装和升级的对话框共用。换版本时先清掉旧的，免得拿着上一个版本的权限去确认。
 */
export function useStoreVersion(packageId: () => string, version: () => string) {
  const detail = shallowRef<StoreVersionOut | null>(null);
  const load = useLatestLoad();

  /** 重新取：没取到，或者没装成、没升成（权限、能不能装都可能变了）时用 */
  function reload(): Promise<void> {
    detail.value = null;
    const [id, chosen] = [packageId(), version()];
    if (id === '' || chosen === '') {
      return Promise.resolve();
    }
    return load.run(
      (signal) => getStoreVersion(id, chosen, signal),
      (next) => {
        detail.value = next;
      },
    );
  }

  watch([packageId, version], () => void reload(), { immediate: true });

  return { detail, load, reload };
}
