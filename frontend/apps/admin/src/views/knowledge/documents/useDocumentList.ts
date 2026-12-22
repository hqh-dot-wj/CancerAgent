import { computed, type MaybeRefOrGetter, ref, toValue, watch } from 'vue';
import {
  type DocumentListQuery,
  type DocumentSourceType,
  type DocumentStatus,
  listDocuments,
} from '@/api/knowledgeDocuments';
import { useCursorList } from '@/composables/useCursorList';
import { useInterval } from '@/composables/useInterval';
import { ACTIVE_STATUSES, settledBetween } from './documentFormat';

/** 本页有上传中、处理中、删除中的行时的刷新间隔 */
export const POLL_MS = 5000;

export interface DocumentFilters {
  status?: DocumentStatus;
  /** 文件名关键词，已去掉首尾空白 */
  q: string;
  /** 命中任一即可 */
  tags?: string[];
  source_type?: DocumentSourceType;
  /** true 只看已过期，false 只看未过期，不传不过滤 */
  expired?: boolean;
}

export interface DocumentListOptions {
  kbId: () => string;
  /** 页签正显示；为假时暂停轮询 */
  active: MaybeRefOrGetter<boolean>;
  /** 有文档走到终态（就绪、失败、删完）时调用 */
  onSettled: () => void;
}

export function documentQuery(filters: DocumentFilters, cursor?: string): DocumentListQuery {
  const tags = filters.tags?.length ? filters.tags : undefined;
  return {
    status: filters.status,
    q: filters.q || undefined,
    tags,
    source_type: filters.source_type,
    expired: filters.expired,
    cursor,
  };
}

/**
 * 文档表的数据：筛选变化或换了知识库时回到第一页；本页还有会自己变化的行、且页签显示时每 POLL_MS 刷新本页
 * （页面隐藏时由 useInterval 暂停）。轮询用 refresh 静默刷新：表格不闪加载遮罩，失败时保留现有数据；
 * 增删改之后由调用方用 reload。
 */
export function useDocumentList(options: DocumentListOptions) {
  const filters = ref<DocumentFilters>({ q: '' });
  const list = useCursorList((cursor) =>
    listDocuments(options.kbId(), documentQuery(filters.value, cursor)),
  );
  const busy = computed(() => list.items.some((doc) => ACTIVE_STATUSES.has(doc.status)));

  watch(filters, () => void list.reset());
  watch(options.kbId, () => void list.reset());
  watch(
    () => list.items,
    (next, previous) => {
      if (settledBetween(previous, next)) {
        options.onSettled();
      }
    },
  );
  useInterval(() => list.refresh(), POLL_MS, {
    active: () => toValue(options.active) && busy.value,
  });
  return { filters, list, busy };
}
