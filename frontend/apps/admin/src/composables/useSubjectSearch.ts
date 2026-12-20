import { ref, shallowRef, type Ref, type ShallowRef } from 'vue';
import type { DirectorySearchQuery, SearchableSubjectType, SubjectOut } from '@/api/directory';

/** 后端选人接口的关键词长度上限（app/iam/schemas/directory.py） */
export const DIRECTORY_QUERY_MAX_LENGTH = 64;

export type SubjectSearcher = (
  query: DirectorySearchQuery,
  signal: AbortSignal,
) => Promise<SubjectOut[]>;

export interface SubjectSearch {
  found: ShallowRef<SubjectOut[]>;
  loading: Ref<boolean>;
  /** 最近一次搜索失败（如没有 iam.directory.read）；再搜一次时清空 */
  failed: Ref<boolean>;
  search(keyword: string, type?: SearchableSubjectType): Promise<void>;
}

function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError';
}

/**
 * 选人下拉的远程搜索：新的搜索会中止上一次请求，返回时不是最新一次就丢弃；
 * 关键词为空时不发请求，直接清空结果。
 */
export function useSubjectSearch(searcher: SubjectSearcher): SubjectSearch {
  const found = shallowRef<SubjectOut[]>([]);
  const loading = ref(false);
  const failed = ref(false);
  let latest = 0;
  let controller: AbortController | undefined;

  async function search(keyword: string, type?: SearchableSubjectType): Promise<void> {
    controller?.abort();
    controller = undefined;
    latest += 1;
    const ticket = latest;
    const q = keyword.trim().slice(0, DIRECTORY_QUERY_MAX_LENGTH);
    failed.value = false;
    if (q === '') {
      found.value = [];
      loading.value = false;
      return;
    }
    const current = new AbortController();
    controller = current;
    loading.value = true;
    try {
      const result = await searcher({ q, type }, current.signal);
      if (ticket === latest) {
        found.value = result;
      }
    } catch (error) {
      if (ticket === latest && !isAbort(error)) {
        found.value = [];
        failed.value = true;
      }
    } finally {
      if (ticket === latest) {
        loading.value = false;
      }
    }
  }

  return { found, loading, failed, search };
}
