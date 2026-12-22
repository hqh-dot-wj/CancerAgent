/**
 * 用量页测试共用的数据与操作（只给 *.test.ts 用）。
 */
import type {
  UsageGroupBy,
  UsageGroupRowOut,
  UsageGroupsOut,
  UsageRecordOut,
  UsageSummaryOut,
  UsageTotalsOut,
  UsageTrendOut,
  UsageTrendPointOut,
} from '@/api/modelHubUsage';
import type { CursorPage } from '@/composables/useCursorList';
import { flush } from '@/testing';

const LATENCY_MS = 420;

export function totals(extra: Partial<UsageTotalsOut> = {}): UsageTotalsOut {
  return {
    calls: 0,
    failed_calls: 0,
    input_tokens: 0,
    output_tokens: 0,
    reasoning_tokens: 0,
    cached_input_tokens: 0,
    cost_cny: 0,
    unit_quantity: {},
    estimated_calls: 0,
    p50_latency_ms: null,
    p95_latency_ms: null,
    ...extra,
  };
}

export function summaryOut(extra: Partial<UsageTotalsOut> = {}): UsageSummaryOut {
  return {
    ...totals(extra),
    since: '2026-12-15T16:00:00Z',
    until: '2026-12-22T16:00:00Z',
  };
}

export function groupRow(
  key: string | null,
  extra: Partial<UsageGroupRowOut> = {},
): UsageGroupRowOut {
  return { ...totals({ calls: 1 }), key, label: null, ...extra };
}

export function groupsOut(
  groupBy: UsageGroupBy,
  items: UsageGroupRowOut[],
  others: UsageTotalsOut | null = null,
): UsageGroupsOut {
  return { group_by: groupBy, items, others };
}

export function trendPoint(
  bucketStart: string,
  extra: Partial<UsageTrendPointOut> = {},
): UsageTrendPointOut {
  return {
    bucket_start: bucketStart,
    calls: 0,
    failed_calls: 0,
    input_tokens: 0,
    output_tokens: 0,
    cost_cny: 0,
    ...extra,
  };
}

export function trendOut(points: UsageTrendPointOut[]): UsageTrendOut {
  return { granularity: 'day', tz: 'Asia/Shanghai', points };
}

export function record(id: string, extra: Partial<UsageRecordOut> = {}): UsageRecordOut {
  return {
    id,
    created_at: '2026-12-20T06:03:09Z',
    provider_id: 'prv_1',
    provider_name: '百炼',
    model_id: 'm1',
    model_label: '通义千问',
    credential_id: null,
    category: 'llm',
    purpose: 'hit_test',
    requested_target: null,
    kb_id: null,
    document_id: null,
    user_id: null,
    input_tokens: 0,
    output_tokens: 0,
    reasoning_tokens: 0,
    cached_input_tokens: 0,
    billing_unit: 'token',
    unit_quantity: 0,
    cost_cny: 0,
    latency_ms: LATENCY_MS,
    ttft_ms: null,
    transition: 'primary',
    transition_reason: null,
    status: 'ok',
    error_code: null,
    estimated_usage: false,
    ...extra,
  };
}

export function page<T>(items: T[]): CursorPage<T> {
  return { items, next_cursor: null, has_more: false, total: items.length, total_capped: false };
}

/** 单选按钮组里点文字为 text 的一项 */
export async function chooseRadio(group: Element | null, text: string): Promise<void> {
  const button = [...(group?.querySelectorAll('.el-radio-button') ?? [])].find(
    (item) => item.textContent?.trim() === text,
  );
  const input = button?.querySelector('input');
  if (!input) {
    throw new Error(`选项不存在：${text}`);
  }
  input.click();
  await flush();
}

export function radioTexts(group: Element | null): string[] {
  return [...(group?.querySelectorAll('.el-radio-button') ?? [])].map(
    (item) => item.textContent?.trim() ?? '',
  );
}

export function tableRows(scope: ParentNode | null): HTMLElement[] {
  return [...(scope?.querySelectorAll<HTMLElement>('.el-table__body tr') ?? [])];
}

/** 每一行第一格的文字 */
export function firstCells(scope: ParentNode | null): string[] {
  return tableRows(scope).map((row) => row.querySelector('td')?.textContent?.trim() ?? '');
}
