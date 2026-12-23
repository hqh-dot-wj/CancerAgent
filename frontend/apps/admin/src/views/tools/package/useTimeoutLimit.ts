import { type Ref, ref, watch } from 'vue';
import { getToolPackage } from '@/api/packages';
import type { ToolOut } from '@/api/tools';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { TIMEOUT_SECONDS_MAX } from '../list/toolForm';

/**
 * 工具的超时最多能设几秒：从仓库装的只能在包声明的时限以内往下调（store-v1.md 7.1），别的工具是平台的上限。
 * 工具详情里没有包的时限，要另外取；没取到时先按平台的上限，超了由后端拒绝。
 */
export function useTimeoutLimit(tool: () => ToolOut): Readonly<Ref<number>> {
  const limit = ref(TIMEOUT_SECONDS_MAX);
  const load = useLatestLoad();

  watch(
    () => tool().package?.version,
    (version) => {
      limit.value = TIMEOUT_SECONDS_MAX;
      if (version === undefined) {
        return;
      }
      const { id } = tool();
      void load.run(
        (signal) => getToolPackage(id, signal),
        (pkg) => {
          limit.value = Math.min(pkg.permissions.limits.timeout_seconds, TIMEOUT_SECONDS_MAX);
        },
      );
    },
    { immediate: true },
  );
  return limit;
}
