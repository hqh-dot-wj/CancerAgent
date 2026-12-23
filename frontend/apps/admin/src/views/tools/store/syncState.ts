import { formatDate, formatDateTime } from '@agent-platform/shared';
import type { StoreStatusOut, StoreSyncHealth } from '@/api/store';
import type { StatusTone } from '@/components/common/types';

/** 目录的同步状态怎么显示（docs/design/store-v1.md 6.4、12.1）；文案是 toolStore.sync.health.<状态> */
export const HEALTH_TONES: Readonly<Record<StoreSyncHealth, StatusTone>> = {
  ok: 'success',
  failed: 'danger',
  expired: 'danger',
  never: 'info',
};

const TIME_START = 11;
const TIME_END = 16;

/** 今天的只写时分，如「10:20」；更早的带上日期 */
export function syncTimeText(value: string | null, now: Date = new Date()): string {
  const text = formatDateTime(value);
  return formatDate(value) === formatDate(now) ? text.slice(TIME_START, TIME_END) : text;
}

/** 正在等的一次同步 */
export interface SyncWait {
  /** 开始等的时候，上一次同步的时间；跑完一次才会变 */
  readonly before: string | null;
  /** 见过它在跑 */
  readonly seen: boolean;
  readonly polls: number;
}

/** 跑完了：现在不在跑，而且见过它在跑，或者留下了一次新的记录（投递后要等后台任务开始，起初可能还没在跑） */
export function syncFinished(status: StoreStatusOut | null, wait: SyncWait): boolean {
  return (
    status !== null && !status.syncing && (wait.seen || status.last_attempt_at !== wait.before)
  );
}
