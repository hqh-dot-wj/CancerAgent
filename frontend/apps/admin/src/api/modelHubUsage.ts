import type { components, operations } from '@agent-platform/api-client';
import type { CursorPage } from '@/composables/useCursorList';
import { api } from './client';
import { MODEL_HUB_PATH } from './modelHub';
import { toCursorPage } from './page';

type Schemas = components['schemas'];

/*
 * 用量接口（docs/design/model-hub-v2.md 第 5 节），都要 model.read。
 * 按 kb、user、credential 分组或筛选，以及明细，要 model.manage，没有时返回 403。
 */

export type UsagePurpose = Schemas['UsagePurpose'];
export type UsageGroupBy = Schemas['UsageGroupBy'];
export type UsageGranularity = Schemas['UsageGranularity'];
export type UsageTotalsOut = Schemas['UsageTotalsOut'];
export type UsageSummaryOut = Schemas['UsageSummaryOut'];
/** key 为空表示未标注；label 为空时显示 key */
export type UsageGroupRowOut = Schemas['UsageGroupRowOut'];
export type UsageGroupsOut = Schemas['UsageGroupsOut'];
export type UsageTrendPointOut = Schemas['UsageTrendPointOut'];
export type UsageTrendOut = Schemas['UsageTrendOut'];
export type UsageRecordOut = Schemas['UsageRecordOut'];

type SummaryOperation =
  operations['usage_summary_endpoint_api_admin_v1_model_hub_usage_summary_get'];
type GroupsOperation = operations['usage_groups_endpoint_api_admin_v1_model_hub_usage_groups_get'];
type TrendOperation = operations['usage_trend_endpoint_api_admin_v1_model_hub_usage_trend_get'];
type RecordsOperation =
  operations['usage_records_endpoint_api_admin_v1_model_hub_usage_records_get'];
type UsageRecordPage = Schemas['CursorPage_UsageRecordOut_'];

/** 通用筛选：since、until 是带时区的 ISO 8601，默认近 7 天；purpose 传 'none' 表示未标注 */
export type UsageFilters = NonNullable<SummaryOperation['parameters']['query']>;
export type UsageGroupsQuery = GroupsOperation['parameters']['query'];
export type UsageTrendQuery = NonNullable<TrendOperation['parameters']['query']>;
export type UsageRecordsQuery = NonNullable<RecordsOperation['parameters']['query']>;

/** 未标注用途的筛选值（含上线前的历史流水） */
export const UNLABELED_PURPOSE = 'none';

const USAGE_PATH = `${MODEL_HUB_PATH}/usage`;

export function getUsageSummary(
  query: UsageFilters,
  signal?: AbortSignal,
): Promise<UsageSummaryOut> {
  return api.request<UsageSummaryOut>(`${USAGE_PATH}/summary`, { query, signal });
}

/** items 按费用、调用数降序，limit 以外的合并进 others */
export function getUsageGroups(
  query: UsageGroupsQuery,
  signal?: AbortSignal,
): Promise<UsageGroupsOut> {
  return api.request<UsageGroupsOut>(`${USAGE_PATH}/groups`, { query, signal });
}

/** 空桶补 0；按小时时时间范围不超过 7 天 */
export function getUsageTrend(
  query: UsageTrendQuery,
  signal?: AbortSignal,
): Promise<UsageTrendOut> {
  return api.request<UsageTrendOut>(`${USAGE_PATH}/trend`, { query, signal });
}

/** 明细按时间倒序翻页（要 model.manage） */
export async function listUsageRecords(
  query: UsageRecordsQuery,
  signal?: AbortSignal,
): Promise<CursorPage<UsageRecordOut>> {
  const page = await api.request<UsageRecordPage>(`${USAGE_PATH}/records`, { query, signal });
  return toCursorPage(page);
}
