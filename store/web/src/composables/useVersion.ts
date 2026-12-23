import { computed, reactive, shallowRef } from 'vue';
import { useRoute } from 'vue-router';
import { getVersion } from '@/api/packages';
import type { VersionDetail, VersionRef } from '@/api/types';
import { isSettling } from '@/components/package/versionStatus';
import { useLatestLoad } from './useLatestLoad';
import { usePolling } from './usePolling';

/**
 * 地址里的那个版本，版本详情和审核页共用：创建时加载，状态会自己变的时候隔几秒刷新一次。
 * 返回值不要解构。
 */
export function useVersion() {
  const { params } = useRoute();
  const reference: VersionRef = {
    namespace: String(params.namespace),
    name: String(params.name),
    version: String(params.version),
  };
  const detail = shallowRef<VersionDetail>();
  const load = useLatestLoad();

  function reload(quiet = false): Promise<void> {
    return load.run(
      () => getVersion(reference),
      (next) => (detail.value = next),
      quiet,
    );
  }

  usePolling(
    () => reload(true),
    () => detail.value !== undefined && isSettling(detail.value),
  );
  void reload();

  const title = computed(() => {
    const { package: pkg, version } = detail.value ?? {};
    return `${pkg?.display_name ?? ''} ${version ?? ''}`;
  });
  return reactive({ reference, detail, load, title, reload });
}
