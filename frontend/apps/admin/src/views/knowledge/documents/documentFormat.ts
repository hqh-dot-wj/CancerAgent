import { EMPTY_VALUE } from '@agent-platform/shared';
import type { DocumentOut, DocumentStatus } from '@/api/knowledgeDocuments';
import type { StatusTone } from '@/components/common/types';

/** 状态筛选的选项，顺序同处理流程 */
export const DOCUMENT_STATUSES: readonly DocumentStatus[] = [
  'uploading',
  'processing',
  'ready',
  'failed',
  'deleting',
];

/** 还会自己变化的状态：本页有这些行时轮询 */
export const ACTIVE_STATUSES: ReadonlySet<string> = new Set<DocumentStatus>([
  'uploading',
  'processing',
  'deleting',
]);

const TONES: Readonly<Record<DocumentStatus, StatusTone>> = {
  uploading: 'info',
  processing: 'primary',
  ready: 'success',
  failed: 'danger',
  deleting: 'info',
};

/** 列定义收集时会拿空行调插槽，status 可能缺省 */
export function statusTone(status: DocumentStatus | undefined): StatusTone {
  return status ? TONES[status] : 'info';
}

const BYTES_PER_KB = 1024;
const BYTES_PER_MB = BYTES_PER_KB * BYTES_PER_KB;

/** 不到 1 MB 按 KB 向上取整（小文件也显示 1 KB），否则按 MB 保留一位小数 */
export function formatSize(bytes: number | undefined): string {
  if (typeof bytes !== 'number') {
    return EMPTY_VALUE;
  }
  if (bytes < BYTES_PER_MB) {
    return `${Math.ceil(bytes / BYTES_PER_KB)} KB`;
  }
  return `${(bytes / BYTES_PER_MB).toFixed(1)} MB`;
}

/** 详情里只显示 sha256 的前 12 位 */
export const SHA_PREFIX_LENGTH = 12;

export function shaPrefix(sha256: string | undefined): string {
  return sha256 ? sha256.slice(0, SHA_PREFIX_LENGTH) : EMPTY_VALUE;
}

/**
 * 两次加载之间有没有文档走到终态：处理中的变成就绪或失败，或删除中的从本页消失（已删完）。
 * 走到终态时知识库的文档数、分块数会变，页签据此通知详情页刷新读数。
 */
export function settledBetween(
  previous: readonly DocumentOut[],
  next: readonly DocumentOut[],
): boolean {
  const now = new Map(next.map((doc) => [doc.id, doc.status]));
  return previous.some((doc) => {
    if (!ACTIVE_STATUSES.has(doc.status)) {
      return false;
    }
    const status = now.get(doc.id);
    return status === undefined ? doc.status === 'deleting' : !ACTIVE_STATUSES.has(status);
  });
}

/** 取带参数文案的函数（useI18n() 的 t 满足它） */
export interface DurationTranslator {
  t(key: string, named: Record<string, unknown>): string;
}

const MS_PER_SECOND = 1000;
const SECONDS_PER_MINUTE = 60;
const MINUTES_PER_HOUR = 60;
const DURATION = 'kbDocuments.duration';

/** 如「12.3 秒」「2 分 5 秒」「1 小时 3 分」 */
export function formatDuration(ms: number, i18n: DurationTranslator): string {
  const seconds = Math.max(ms, 0) / MS_PER_SECOND;
  if (seconds < SECONDS_PER_MINUTE) {
    return i18n.t(`${DURATION}.seconds`, { n: Number(seconds.toFixed(1)) });
  }
  const totalMinutes = Math.floor(Math.round(seconds) / SECONDS_PER_MINUTE);
  const rest = Math.round(seconds) % SECONDS_PER_MINUTE;
  if (totalMinutes < MINUTES_PER_HOUR) {
    return i18n.t(`${DURATION}.minutes`, { m: totalMinutes, s: rest });
  }
  const hours = Math.floor(totalMinutes / MINUTES_PER_HOUR);
  return i18n.t(`${DURATION}.hours`, { h: hours, m: totalMinutes % MINUTES_PER_HOUR });
}

/** 两个时间点之间的毫秒数；缺一个、解析不了或结束早于开始时为 undefined */
export function elapsedMs(
  start: string | null | undefined,
  end: string | null | undefined,
): number | undefined {
  if (!start || !end) {
    return undefined;
  }
  const ms = Date.parse(end) - Date.parse(start);
  return Number.isFinite(ms) && ms >= 0 ? ms : undefined;
}

/** 上传中、删除中的文档没有可下载的原文件（后端 409 DOCUMENT_STATE_CONFLICT） */
export function downloadable(status: DocumentStatus | undefined): boolean {
  return status !== undefined && status !== 'uploading' && status !== 'deleting';
}

/** 手工修改过、重建时可能被源文件覆盖的段落数：改过的加删过的（knowledge-admin-v2.md 第 4 节） */
export function manualEditCount(
  detail: { edited_paragraph_count?: number; removed_paragraph_count?: number } | undefined,
): number {
  return (detail?.edited_paragraph_count ?? 0) + (detail?.removed_paragraph_count ?? 0);
}
