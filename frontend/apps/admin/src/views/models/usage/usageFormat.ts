/**
 * 用量页的数值格式：次数、Token 带千分位，费用到分（小额保留到 4 位小数），失败率到 0.1%。
 * 空值显示 EMPTY_VALUE；表格列插槽可能拿到缺字段的行，这里都要接住 undefined。
 */
import { EMPTY_VALUE, formatDate } from '@agent-platform/shared';
import type { UsageGranularity } from '@/api/modelHubUsage';

type MaybeNumber = number | null | undefined;

const COST_MIN_DIGITS = 2;
const COST_MAX_DIGITS = 4;

const counts = new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 });
const compactCounts = new Intl.NumberFormat(undefined, {
  notation: 'compact',
  maximumFractionDigits: 1,
});
const costs = new Intl.NumberFormat(undefined, {
  minimumFractionDigits: COST_MIN_DIGITS,
  maximumFractionDigits: COST_MAX_DIGITS,
});
const rates = new Intl.NumberFormat(undefined, { style: 'percent', maximumFractionDigits: 1 });

function present(value: MaybeNumber): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

export function formatCount(value: MaybeNumber): string {
  return present(value) ? counts.format(value) : EMPTY_VALUE;
}

/** 纵轴刻度用：大数缩写（12K、1.2M） */
export function formatCompactCount(value: MaybeNumber): string {
  return present(value) ? compactCounts.format(value) : EMPTY_VALUE;
}

export function formatCost(value: MaybeNumber): string {
  return present(value) ? costs.format(value) : EMPTY_VALUE;
}

/** 失败调用数 / 调用数；没有调用时为空 */
export function formatFailureRate(failed: MaybeNumber, calls: MaybeNumber): string {
  return present(failed) && present(calls) && calls > 0
    ? rates.format(failed / calls)
    : EMPTY_VALUE;
}

/** 毫秒取整，不带单位（单位由文案 modelUsage.latency 拼上） */
export function roundedMs(value: MaybeNumber): string | null {
  return present(value) ? counts.format(Math.round(value)) : null;
}

function pad(value: number): string {
  return String(value).padStart(2, '0');
}

/** 趋势横轴：按日「12-20」，按小时「14:00」（浏览器时区） */
export function bucketLabel(bucketStart: string, granularity: UsageGranularity): string {
  const date = new Date(bucketStart);
  return granularity === 'hour'
    ? `${pad(date.getHours())}:00`
    : `${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

/** 趋势悬停标题：按日「2026-12-20」，按小时「2026-12-20 14:00」 */
export function bucketTitle(bucketStart: string, granularity: UsageGranularity): string {
  const day = formatDate(bucketStart);
  return granularity === 'hour' ? `${day} ${bucketLabel(bucketStart, granularity)}` : day;
}
