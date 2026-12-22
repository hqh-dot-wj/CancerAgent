import type { components } from '@agent-platform/api-client';
import type { CursorPage } from '@/composables/useCursorList';
import { api } from './client';
import { kbPath } from './knowledge';
import { toCursorPage } from './page';

type Schemas = components['schemas'];

/** 检索参数：不传的项用知识库的 retrieval_defaults */
export type RetrievalOptions = Schemas['RetrievalOptions'];
export type HitTestIn = Schemas['HitTestIn'];
/** results 是按段落合并后的命中，trace 是执行详情（分词、各路、重排、耗时） */
export type HitTestOut = Schemas['HitTestOut'];
export type HitOut = Schemas['HitOut'];
export type RetrievalTraceOut = Schemas['RetrievalTraceOut'];
export type CandidatePreviewOut = Schemas['CandidatePreviewOut'];
/** 一条候选：route_scores 是各路原始分（向量路是距离，越小越近），outcome 是它的去向 */
export type TraceCandidateOut = Schemas['TraceCandidateOut'];
export type CandidateOutcome = Schemas['CandidateOutcome'];
/** 查询改写：degraded 为 no_model、timeout、error 时改写没有生效 */
export type TraceRewriteOut = Schemas['TraceRewriteOut'];
export type TraceBudgetOut = Schemas['TraceBudgetOut'];
/** 期望段落的展示信息：文档名、标题路径、摘要 */
export type ExpectedParagraphOut = Schemas['ExpectedParagraphOut'];

/** 评测用例：stale_paragraph_ids 是期望段落里已失效的（文档被删或重建） */
export type EvalCaseOut = Schemas['EvalCaseOut'];
export type EvalCaseIn = Schemas['EvalCaseIn'];
export type EvalSynthesizeIn = Schemas['EvalSynthesizeIn'];
export type EvalSynthesizeOut = Schemas['EvalSynthesizeOut'];
export type SynthesizedCaseOut = Schemas['SynthesizedCaseOut'];
export type MissedQueryOut = Schemas['MissedQueryOut'];
export type MissedQueryRecordIn = Schemas['MissedQueryRecordIn'];
export type MissedQueryStatus = Schemas['MissedQueryStatus'];
/** 评测作业详情：结束后 metrics、report 才有值 */
export type EvalRunOut = Schemas['EvalRunOut'];
/** 作业列表项：不带逐条结果 */
export type EvalRunBriefOut = Schemas['EvalRunBriefOut'];
export type EvalRunStatus = Schemas['EvalRunStatus'];
export type EvalMetricsOut = Schemas['EvalMetricsOut'];
export type EvalReportOut = Schemas['EvalReportOut'];
export type CaseResultOut = Schemas['CaseResultOut'];

/** 每个知识库最多这么多条评测用例（后端 EVAL_CASES_LIMIT） */
export const EVAL_CASES_MAX = 100;
/** 一条用例最多这么多个期望段落 */
export const EVAL_CASE_PARAGRAPHS_MAX = 20;
/** 检索问题的最大长度 */
export const QUERY_MAX_LENGTH = 500;

/** 未结束的评测作业状态：这时不能再提交，页面要轮询 */
export const ACTIVE_EVAL_RUN_STATUSES: readonly EvalRunStatus[] = ['queued', 'running'];

function casePath(kbId: string, caseId: string): string {
  return kbPath(kbId, `/eval-cases/${encodeURIComponent(caseId)}`);
}

/** 要 view：用真实检索链路跑一次，不写调用日志 */
export function hitTest(kbId: string, body: HitTestIn, signal?: AbortSignal): Promise<HitTestOut> {
  return api.request<HitTestOut>(kbPath(kbId, '/hit-test'), { method: 'POST', body, signal });
}

// ---------------------------------------------------------------- 评测集

export async function listEvalCases(
  kbId: string,
  cursor?: string,
  signal?: AbortSignal,
): Promise<CursorPage<EvalCaseOut>> {
  const page = await api.request<Schemas['CursorPage_EvalCaseOut_']>(kbPath(kbId, '/eval-cases'), {
    query: { cursor },
    signal,
  });
  return toCursorPage(page);
}

/** 要 edit；到上限时返回 409 EVAL_CASES_LIMIT */
export function createEvalCase(kbId: string, body: EvalCaseIn): Promise<EvalCaseOut> {
  return api.request<EvalCaseOut>(kbPath(kbId, '/eval-cases'), { method: 'POST', body });
}

/** 整条替换问题和期望段落 */
export function updateEvalCase(
  kbId: string,
  caseId: string,
  body: EvalCaseIn,
): Promise<EvalCaseOut> {
  return api.request<EvalCaseOut>(casePath(kbId, caseId), { method: 'PUT', body });
}

export async function deleteEvalCase(kbId: string, caseId: string): Promise<void> {
  await api.request<unknown>(casePath(kbId, caseId), { method: 'DELETE' });
}

/** 按文档均匀抽样段落，调对话模型合成候选评测题 */
export function synthesizeEvalCases(
  kbId: string,
  body: EvalSynthesizeIn,
): Promise<EvalSynthesizeOut> {
  return api.request<EvalSynthesizeOut>(kbPath(kbId, '/eval-cases/synthesize'), {
    method: 'POST',
    body,
  });
}

/** 批量保存勾选审核通过的评测用例 */
export function batchCreateEvalCases(kbId: string, cases: EvalCaseIn[]): Promise<EvalCaseOut[]> {
  return api.request<EvalCaseOut[]>(kbPath(kbId, '/eval-cases/batch'), {
    method: 'POST',
    body: { cases },
  });
}

// ---------------------------------------------------------------- 待优化问题回流池

export async function listMissedQueries(
  kbId: string,
  query: { status?: MissedQueryStatus; cursor?: string } = {},
  signal?: AbortSignal,
): Promise<CursorPage<MissedQueryOut>> {
  const page = await api.request<Schemas['CursorPage_MissedQueryOut_']>(
    kbPath(kbId, '/missed-queries'),
    { query, signal },
  );
  return toCursorPage(page);
}

export function recordMissedQuery(
  kbId: string,
  body: MissedQueryRecordIn,
): Promise<MissedQueryOut> {
  return api.request<MissedQueryOut>(kbPath(kbId, '/missed-queries'), { method: 'POST', body });
}

export function updateMissedQueryStatus(
  kbId: string,
  itemId: string,
  status: MissedQueryStatus,
): Promise<MissedQueryOut> {
  return api.request<MissedQueryOut>(
    kbPath(kbId, `/missed-queries/${encodeURIComponent(itemId)}`),
    { method: 'PATCH', body: { status } },
  );
}

export async function deleteMissedQuery(kbId: string, itemId: string): Promise<void> {
  await api.request<unknown>(kbPath(kbId, `/missed-queries/${encodeURIComponent(itemId)}`), {
    method: 'DELETE',
  });
}

// ---------------------------------------------------------------- 评测作业（异步）

/**
 * 要 edit；返回 202 和排队中的作业，之后轮询 getEvalRun。
 * 已有未结束的作业时返回 409 EVAL_RUN_ACTIVE；用例都已失效时返回 409 EVAL_CASES_EMPTY。
 */
export function submitEvalRun(kbId: string, options?: RetrievalOptions): Promise<EvalRunOut> {
  return api.request<EvalRunOut>(kbPath(kbId, '/eval-runs'), {
    method: 'POST',
    body: { options: options ?? null },
  });
}

/** 最近的作业在前；只保留最近 20 个已结束的 */
export async function listEvalRuns(
  kbId: string,
  cursor?: string,
  signal?: AbortSignal,
): Promise<CursorPage<EvalRunBriefOut>> {
  const page = await api.request<Schemas['CursorPage_EvalRunBriefOut_']>(
    kbPath(kbId, '/eval-runs'),
    { query: { cursor }, signal },
  );
  return toCursorPage(page);
}

export function getEvalRun(kbId: string, runId: string, signal?: AbortSignal): Promise<EvalRunOut> {
  return api.request<EvalRunOut>(kbPath(kbId, `/eval-runs/${encodeURIComponent(runId)}`), {
    signal,
  });
}
