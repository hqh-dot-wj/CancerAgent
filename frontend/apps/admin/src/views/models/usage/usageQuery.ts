/**
 * 用量页的筛选状态与查询参数（docs/design/model-hub-v2.md 第 5.1、7.1 节）。
 */
import type {
  UsageFilters,
  UsageGranularity,
  UsageGroupBy,
  UsagePurpose,
} from '@/api/modelHubUsage';

/** 汇总表的维度（不含类别，用量页不按类别看） */
export type UsageDimension = Exclude<UsageGroupBy, 'category'>;
export type UsageStatus = 'ok' | 'error';

/** 只有 model.read 也能看的维度 */
export const READ_DIMENSIONS: readonly UsageDimension[] = ['model', 'provider', 'route', 'purpose'];
/** 要 model.manage 的维度：按库、按人、按凭据会暴露别人的使用情况 */
export const MANAGE_DIMENSIONS: readonly UsageDimension[] = ['kb', 'user', 'credential'];

export const USAGE_STATUSES: readonly UsageStatus[] = ['ok', 'error'];

const PURPOSE_FLAGS: Record<UsagePurpose, true> = {
  ingest_embed: true,
  ocr: true,
  figure_describe: true,
  question_generate: true,
  space_backfill: true,
  hit_test: true,
  eval_run: true,
  eval_synthesize: true,
  retrieval: true,
  chat: true,
  connectivity_test: true,
  agent_task: true,
  agent_debug: true,
};
/** 用途的全部取值（按枚举顺序）；用 Record 写，生成的类型加了取值时这里编译不过 */
export const USAGE_PURPOSES = Object.keys(PURPOSE_FLAGS) as UsagePurpose[];

const DIMENSION_PARAMS = {
  model: 'model_id',
  provider: 'provider_id',
  route: 'requested_target',
  purpose: 'purpose',
  kb: 'kb_id',
  user: 'user_id',
  credential: 'credential_id',
} as const satisfies Record<UsageDimension, keyof UsageFilters>;

export interface UsageFilterValues {
  /** 开始、结束日期，都含当天 */
  range: [Date, Date];
  status: UsageStatus | '';
  /** 各维度的筛选值：模型、供应商、用途来自下拉，其余来自点汇总表的行 */
  dims: Partial<Record<UsageDimension, string>>;
  /** 点汇总表的行时记下的显示名，筛选标签和下拉里用 */
  dimLabels: Partial<Record<UsageDimension, string>>;
}

/** 汇总表的一行被点中：把这个维度的值加进筛选 */
export interface UsagePick {
  dimension: UsageDimension;
  value: string;
  label: string;
}

export const LAST_WEEK_DAYS = 7;
export const LAST_MONTH_DAYS = 30;

function startOfDay(date: Date): Date {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate());
}

function addDays(date: Date, days: number): Date {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate() + days);
}

/** 含今天在内的最近 days 天 */
export function lastDays(days: number, now: Date = new Date()): [Date, Date] {
  const today = startOfDay(now);
  return [addDays(today, 1 - days), today];
}

/** 今天之后的日期不能选 */
export function isFutureDay(date: Date, now: Date = new Date()): boolean {
  return date.getTime() >= addDays(startOfDay(now), 1).getTime();
}

export function defaultFilterValues(now: Date = new Date()): UsageFilterValues {
  return { range: lastDays(LAST_WEEK_DAYS, now), status: '', dims: {}, dimLabels: {} };
}

/** 只选了一天时按小时看，否则按日 */
export function granularityOf(range: [Date, Date]): UsageGranularity {
  return startOfDay(range[0]).getTime() === startOfDay(range[1]).getTime() ? 'hour' : 'day';
}

/** 浏览器所在时区；趋势按它分桶，和界面上显示的时间一致 */
export function browserTimeZone(): string {
  return Intl.DateTimeFormat().resolvedOptions().timeZone;
}

/** 日期范围换成接口的 since、until：从开始日 0 点到结束日次日 0 点 */
function rangeBounds([start, end]: [Date, Date]): { since: string; until: string } {
  return {
    since: startOfDay(start).toISOString(),
    until: addDays(startOfDay(end), 1).toISOString(),
  };
}

export function buildUsageFilters(values: UsageFilterValues): UsageFilters {
  const query: Record<string, string> = rangeBounds(values.range);
  for (const [dimension, value] of Object.entries(values.dims)) {
    if (value) {
      query[DIMENSION_PARAMS[dimension as UsageDimension]] = value;
    }
  }
  if (values.status) {
    query.status = values.status;
  }
  return query as UsageFilters;
}

/** 改一个维度的筛选值；value 为空时去掉这个条件 */
export function withDimension(
  values: UsageFilterValues,
  dimension: UsageDimension,
  value: string | undefined,
  label?: string,
): UsageFilterValues {
  const dims = { ...values.dims, [dimension]: value || undefined };
  const dimLabels = { ...values.dimLabels, [dimension]: value ? label : undefined };
  return { ...values, dims, dimLabels };
}
