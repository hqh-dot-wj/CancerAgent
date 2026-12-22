import { shallowRef } from 'vue';
import { getKbUsage, type KbUsageOut, type KbUsagePurposeOut } from '@/api/knowledge';
import { useLatestLoad } from '@/composables/useLatestLoad';

/** 页头读数的时间范围 */
export const KB_USAGE_DAYS = 30;
/** 文档详情的时间范围：取接口上限，入库时的花费多半早于 30 天 */
export const DOCUMENT_USAGE_DAYS = 90;

export interface KbUsageOptions {
  kbId: () => string;
  /** 只算这份文档 */
  documentId?: () => string | undefined;
  days: number;
  /** 为假时不请求（没有 view 的人调不了 /usage） */
  enabled: () => boolean;
}

/**
 * 知识库（或其中一份文档）近 days 天的模型花费，按用途拆开。
 * 不要解构 load，直接用 load.loading。
 */
export function useKbUsage(options: KbUsageOptions) {
  const load = useLatestLoad();
  const usage = shallowRef<KbUsageOut>();

  function reload(): Promise<void> {
    if (!options.enabled()) {
      usage.value = undefined;
      return Promise.resolve();
    }
    const kbId = options.kbId();
    const query = { days: options.days, document_id: options.documentId?.() };
    return load.run(
      (signal) => getKbUsage(kbId, query, signal),
      (next) => {
        usage.value = next;
      },
    );
  }

  return { usage, load, reload };
}

/** 用途一行：花费（元）与调用次数；purpose 为空是未标注 */
export interface UsageRow {
  purpose: string | null;
  costCny: number;
  calls: number;
}

/** 按花费从高到低；exclude 里的用途不列（如文档详情里 OCR、图片识别已单独显示） */
export function usageRows(
  usage: KbUsageOut | undefined,
  exclude: readonly string[] = [],
): UsageRow[] {
  const rows = (usage?.by_purpose ?? []).filter(
    (row: KbUsagePurposeOut) => !exclude.includes(row.purpose ?? ''),
  );
  return rows
    .map((row) => ({ purpose: row.purpose ?? null, costCny: row.cost_cny, calls: row.calls }))
    .sort((left, right) => right.costCny - left.costCny);
}

export function rowsTotal(rows: readonly UsageRow[]): number {
  return rows.reduce((sum, row) => sum + row.costCny, 0);
}
