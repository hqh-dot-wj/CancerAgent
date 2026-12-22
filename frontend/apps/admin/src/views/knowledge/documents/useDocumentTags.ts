import { shallowRef, watch } from 'vue';
import { listDocumentTags, type TagCountOut } from '@/api/knowledge';
import { useLatestLoad } from '@/composables/useLatestLoad';

/**
 * 本库文档的标签（按文档数倒序，最多 200 个）：标签筛选的选项。换库时重新拉；
 * 改了标签（单个、批量）、删了文档之后由调用方 reload。拉不到时选项为空，不打扰。
 */
export function useDocumentTags(kbId: () => string) {
  const load = useLatestLoad();
  const tags = shallowRef<TagCountOut[]>([]);

  function reload(): Promise<void> {
    const id = kbId();
    return load.run(
      (signal) => listDocumentTags(id, signal),
      (next) => {
        tags.value = next;
      },
    );
  }

  watch(kbId, () => void reload(), { immediate: true });
  return { tags, reload };
}
