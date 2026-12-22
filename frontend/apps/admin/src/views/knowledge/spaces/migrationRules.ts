import {
  CANCELABLE_MIGRATION_STATUSES,
  FINISHED_MIGRATION_STATUSES,
  type MigrationOut,
  type MigrationStatus,
  RETIRABLE_MIGRATION_STATUSES,
  RUNNING_MIGRATION_STATUSES,
} from '@/api/knowledgeSpaces';
import type { StatusTone } from '@/components/common/types';

/**
 * 换模型页签的纯规则：每个状态出现哪些操作、状态颜色、进度、评测指标的读取。
 * 操作规则同后端状态机 app/knowledge/spaces/state.py 的 TRANSITIONS。
 */

/** 行操作，按显示顺序 */
export type MigrationAction = 'switch' | 'rollback' | 'retire' | 'retry' | 'cancel';

const ACTION_ORDER: readonly MigrationAction[] = [
  'switch',
  'rollback',
  'retire',
  'retry',
  'cancel',
];

const ACTION_ALLOWED: Readonly<Record<MigrationAction, (status: MigrationStatus) => boolean>> = {
  switch: (status) => status === 'ready',
  rollback: (status) => status === 'switched',
  retire: (status) => RETIRABLE_MIGRATION_STATUSES.includes(status),
  retry: (status) => status === 'failed',
  cancel: (status) => CANCELABLE_MIGRATION_STATUSES.includes(status),
};

/** 这个状态能做的操作；不认识的状态什么都不能做 */
export function migrationActions(status: MigrationStatus | undefined): MigrationAction[] {
  if (status === undefined) {
    return [];
  }
  return ACTION_ORDER.filter((action) => ACTION_ALLOWED[action](status));
}

/** 状态颜色：后台推进中 primary、等人操作 warning、在服务 success、失败 danger、已结束 info */
export const MIGRATION_STATUS_TONE: Readonly<Record<MigrationStatus, StatusTone>> = {
  preparing: 'primary',
  backfilling: 'primary',
  verifying: 'primary',
  ready: 'warning',
  switched: 'success',
  rolled_back: 'warning',
  failed: 'danger',
  retired: 'info',
  canceled: 'info',
};

export function isRunning(status: MigrationStatus | undefined): boolean {
  return status !== undefined && RUNNING_MIGRATION_STATUSES.includes(status);
}

/** 有后台正在推进的迁移：要轮询 */
export function hasRunning(items: readonly MigrationOut[]): boolean {
  return items.some((item) => isRunning(item.status));
}

/** 有未结束的迁移：占着知识库，不能再发起 */
export function hasOpen(items: readonly MigrationOut[]): boolean {
  return items.some((item) => !FINISHED_MIGRATION_STATUSES.includes(item.status));
}

const PERCENT = 100;

/** 进度百分比（整数）：回填期间 done 是估算，可能超过 total；没有分块时算完成 */
export function progressPercent(done: number | undefined, total: number | undefined): number {
  if (!total || total <= 0) {
    return PERCENT;
  }
  return Math.min(PERCENT, Math.floor(((done ?? 0) * PERCENT) / total));
}

/** 第几轮补扫只在后台推进时有意义；第 0 轮是首轮回填 */
export function sweepShown(migration: Pick<MigrationOut, 'status' | 'sweep_round'>): boolean {
  return isRunning(migration.status) && (migration.sweep_round ?? 0) > 0;
}

/** 处于保留期的空间（退役时会被清掉），同后端 retired_space：切换后是旧空间，回滚后是新空间 */
export function retainedSpaceId(
  migration: Pick<MigrationOut, 'status' | 'from_space_id' | 'to_space_id'>,
): number | undefined {
  if (migration.status === 'switched') {
    return migration.from_space_id;
  }
  return migration.status === 'rolled_back' ? migration.to_space_id : undefined;
}

/** 知识库保留期空间对应的那次迁移（取它的 retire_after）；不在本页时为 undefined */
export function retentionOf(
  items: readonly MigrationOut[],
  previousSpaceId: number | null | undefined,
): MigrationOut | undefined {
  if (previousSpaceId === null || previousSpaceId === undefined) {
    return undefined;
  }
  return items.find((item) => retainedSpaceId(item) === previousSpaceId);
}

/** id → 状态，用来比较两次加载之间状态有没有变化 */
export function statusIndex(items: readonly MigrationOut[]): Map<string, MigrationStatus> {
  return new Map(items.map((item) => [item.id, item.status]));
}

/** 上次见过的迁移里有状态变了的（新出现的、翻页换掉的不算） */
export function statusChanged(
  before: ReadonlyMap<string, MigrationStatus>,
  items: readonly MigrationOut[],
): boolean {
  return items.some((item) => {
    const previous = before.get(item.id);
    return previous !== undefined && previous !== item.status;
  });
}

// ---------------------------------------------------------------- 评测指标

/** 校验时判定达标的两项指标（后端 verify.judge） */
export const JUDGED_METRIC_KEYS = ['recall_at_5', 'mrr'] as const;
/** 新旧对比列出的指标，按显示顺序：向量路 Recall@5 只看不判 */
export const EVAL_METRIC_KEYS = [...JUDGED_METRIC_KEYS, 'vector_recall_at_5'] as const;
export type EvalMetricKey = (typeof EVAL_METRIC_KEYS)[number];

export interface EvalMetric {
  key: EvalMetricKey;
  /** 旧空间 */
  before: number;
  /** 新空间 */
  after: number;
  /** 新空间这一项是否达标：success / danger；没有评判（没有可评测的用例）时 info */
  tone: StatusTone;
}

// 下降量先按这个精度取整再比，同后端 _DROP_DIGITS：恰好下降 max_drop 算达标
const DROP_SCALE = 1_000_000;

type Tree = Record<string, unknown>;

function asTree(value: unknown): Tree | undefined {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Tree)
    : undefined;
}

function asNumber(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined;
}

function withinDrop(before: number, after: number, maxDrop: number): boolean {
  return Math.round((before - after) * DROP_SCALE) / DROP_SCALE <= maxDrop;
}

function isJudged(key: EvalMetricKey): boolean {
  return (JUDGED_METRIC_KEYS as readonly string[]).includes(key);
}

function metricTone(
  pair: { before: number; after: number },
  maxDrop: number | undefined,
  passed: boolean | null | undefined,
): StatusTone {
  if (passed === null || passed === undefined) {
    return 'info';
  }
  if (maxDrop === undefined) {
    return passed ? 'success' : 'danger';
  }
  return withinDrop(pair.before, pair.after, maxDrop) ? 'success' : 'danger';
}

/**
 * 新旧两组指标，取自 eval_report.metrics（{max_drop, old: {...}, new: {...}}）。
 * eval_report 是宽松的 object：结构不对、缺哪一项就不列哪一项；校验中只有 attempts 时为空。
 */
export function evalMetrics(
  migration: Pick<MigrationOut, 'eval_report' | 'eval_passed'>,
): EvalMetric[] {
  const metrics = asTree(asTree(migration.eval_report)?.metrics);
  const old = asTree(metrics?.old);
  const next = asTree(metrics?.new);
  const maxDrop = asNumber(metrics?.max_drop);
  return EVAL_METRIC_KEYS.flatMap((key) => {
    const before = asNumber(old?.[key]);
    const after = asNumber(next?.[key]);
    if (before === undefined || after === undefined) {
      return [];
    }
    const pair = { before, after };
    const tone = isJudged(key) ? metricTone(pair, maxDrop, migration.eval_passed) : 'info';
    return [{ key, ...pair, tone }];
  });
}

/** 新空间这次评测的用例数：已评测 / 全部；没有评测结果时为空 */
export function evalCaseCount(
  migration: Pick<MigrationOut, 'eval_report'>,
): { evaluated: number; total: number } | null {
  const next = asTree(asTree(asTree(migration.eval_report)?.metrics)?.new);
  const total = asNumber(next?.case_count);
  if (total === undefined) {
    return null;
  }
  return { evaluated: asNumber(next?.evaluated_count) ?? total, total };
}

const METRIC_DIGITS = 3;

export function formatMetric(value: number): string {
  return value.toFixed(METRIC_DIGITS);
}

// ---------------------------------------------------------------- 回填进度

const MINUTE_S = 60;
const HOUR_MIN = 60;

/** 预计剩余：不到一分钟为 null（显示「不到 1 分钟」），否则按分钟向上取整，满一小时再拆出小时 */
export function etaParts(seconds: number): { hours: number; minutes: number } | null {
  if (seconds < MINUTE_S) {
    return null;
  }
  const minutes = Math.ceil(seconds / MINUTE_S);
  return { hours: Math.floor(minutes / HOUR_MIN), minutes: minutes % HOUR_MIN };
}

// ---------------------------------------------------------------- 失败原因

export interface Translator {
  t(key: string): string;
  te(key: string): boolean;
}

/** 写在迁移行上的错误码：先找 kbSpaces.failure，再找文档错误码的文案，都没有时显示错误码；带上详情 */
export function migrationFailureText(
  row: Partial<Pick<MigrationOut, 'error_code' | 'error_detail'>>,
  i18n: Translator,
): string {
  const code = row.error_code ?? '';
  const own = `kbSpaces.failure.${code}`;
  const shared = `knowledge.documentErrors.${code}`;
  const text = i18n.te(own) ? i18n.t(own) : i18n.te(shared) ? i18n.t(shared) : code;
  return row.error_detail ? `${text} · ${row.error_detail}` : text;
}
