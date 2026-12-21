import { EMPTY_VALUE } from '@agent-platform/shared';
import {
  ACTIVE_EVAL_RUN_STATUSES,
  EVAL_CASES_MAX,
  type EvalCaseOut,
  type EvalRunStatus,
  listEvalCases,
} from '@/api/knowledgeRetrieval';
import type { StatusTone } from '@/components/common/types';

const PERCENT = 100;
const PERCENT_DIGITS = 1;
const MRR_DIGITS = 3;

/** 比例显示成百分比，如 0.8333 → 83.3%；没有值时显示占位符 */
export function percent(value: number | null | undefined): string {
  if (value === null || value === undefined) {
    return EMPTY_VALUE;
  }
  return `${Number((value * PERCENT).toFixed(PERCENT_DIGITS))}%`;
}

/** MRR 是 0 到 1 的平均倒数名次，保留 3 位小数 */
export function mrr(value: number | null | undefined): string {
  return value === null || value === undefined ? EMPTY_VALUE : value.toFixed(MRR_DIGITS);
}

export const RUN_TONE: Readonly<Record<EvalRunStatus, StatusTone>> = {
  queued: 'info',
  running: 'primary',
  succeeded: 'success',
  failed: 'danger',
};

export function isActiveRun(status: EvalRunStatus | undefined): boolean {
  return status !== undefined && ACTIVE_EVAL_RUN_STATUSES.includes(status);
}

export interface Translator {
  t(key: string): string;
  te(key: string): boolean;
}

/** 作业的失败原因：有 errors.<CODE> 文案时用文案，否则显示错误码 */
export function runErrorText(code: string | null | undefined, i18n: Translator): string {
  if (!code) {
    return '';
  }
  const key = `errors.${code}`;
  return i18n.te(key) ? i18n.t(key) : code;
}

/**
 * 整个评测集（最多 EVAL_CASES_MAX 条）：作业详情里按 case_id 对问题时一次取全。
 * 后端每页 20 条，沿游标往后取，最多几页。
 */
export async function listAllEvalCases(kbId: string, signal?: AbortSignal): Promise<EvalCaseOut[]> {
  const all: EvalCaseOut[] = [];
  let cursor: string | undefined;
  do {
    const page = await listEvalCases(kbId, cursor, signal);
    all.push(...page.items);
    cursor = page.has_more ? (page.next_cursor ?? undefined) : undefined;
  } while (cursor !== undefined && all.length < EVAL_CASES_MAX);
  return all;
}
