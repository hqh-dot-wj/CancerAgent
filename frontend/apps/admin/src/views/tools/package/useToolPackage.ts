import { shallowRef, watch } from 'vue';
import { getToolPackage, type ToolPackageOut } from '@/api/packages';
import type { ToolOut } from '@/api/tools';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { showStaleProblem } from '../problems';

/**
 * 装着的包的详情（GET /tools/{id}/package，store-v1.md 7.7）：权限、保留的版本、能升到的版本。
 * 工具重新拉回来时（升级、切换、同步发现新版本或吊销）跟着重新取；取的时候留着旧的，页面不闪，
 * 取不到时也留着，另外提示一次。
 */
export function useToolPackage(tool: () => ToolOut) {
  const detail = shallowRef<ToolPackageOut | null>(null);
  const load = useLatestLoad({
    onError: (error) => detail.value && showStaleProblem(error, tool()),
  });

  function reload(): Promise<void> {
    const { id } = tool();
    return load.run(
      (signal) => getToolPackage(id, signal),
      (next) => {
        detail.value = next;
      },
    );
  }

  watch(tool, () => void reload(), { immediate: true });

  return { detail, load, reload };
}
