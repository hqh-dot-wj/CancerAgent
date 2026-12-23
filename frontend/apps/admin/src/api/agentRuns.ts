import type { components, operations } from '@agent-platform/api-client';
import type { CursorPage } from '@/composables/useCursorList';
import { agentPath } from './agents';
import { api, apiConfig, requestWithMeta } from './client';
import { toCursorPage } from './page';

type Schemas = components['schemas'];

/*
 * 调试运行、运行与步骤的接口（docs/design/agent-v1.md 第 8 节「运行」）。
 * 事件流 GET /runs/{id}/events 由 @agent-platform/chat-ui 的 sse 读，地址用 runEventsUrl。
 * 发起调试运行走 requestWithMeta：400 GRAPH_INVALID 时用 problemIssues(error) 取出问题；
 * 412 是 draft_revision 不是最新的，429 DEBUG_RUN_LIMIT 是自己同时跑的太多。
 */

/** full 跑整张图；single_node、from_node 在 M2.2 */
export type DebugMode = Schemas['DebugMode'];
/** draft_revision 必须等于当前草稿的 revision；debug_session_id 第一轮不填 */
export type DebugRunCreateIn = Schemas['DebugRunCreateIn'];
export type DebugRunCreatedOut = Schemas['DebugRunCreatedOut'];
export type DebugRunListItem = Schemas['DebugRunListItem'];
/** 按 debug_session_id 过滤，游标分页 */
export type DebugRunListQuery = NonNullable<
  operations['list_debug_runs_endpoint_api_admin_v1_agents__agent_id__debug_runs_get']['parameters']['query']
>;
/** 一次运行：answer（对话型）或 outputs（任务型）、用量、错误、pending */
export type RunOut = Schemas['RunOut'];
export type RunStatus = Schemas['RunStatus'];
export type RunUsageOut = Schemas['RunUsageOut'];
export type RunErrorOut = Schemas['RunErrorOut'];
/** 运行错误码（不是接口错误）：文案在 agentRuns.errorCodes.<CODE> */
export type RunErrorCode = Schemas['RunErrorCode'];
/** 待处理项（M2.3）：工具确认或人工输入，按 kind 区分 */
export type PendingItem = RunOut['pending'][number];
/** 步骤列表的一项：*_preview 是截断后的值 */
export type RunStepOut = Schemas['RunStepOut'];
/** 一个步骤的完整 input、output（各不超过 64 KiB，超出时 *_truncated 为真） */
export type RunStepDetailOut = Schemas['RunStepDetailOut'];
export type StepStatus = Schemas['StepStatus'];
/** 产出文件的下载地址（store-v1.md 10.5）：预签名，打开就是下载 */
export type RunFileLinkOut = Schemas['RunFileLinkOut'];
/** 变量池（M2.2）：运行结束或暂停时存下，之前各组为空 */
export type RunVariablesOut = Schemas['RunVariablesOut'];
export type RunVariableOut = Schemas['RunVariableOut'];
/** 调试运行的 400：GRAPH_INVALID 带 issues，RUN_INPUT_INVALID 带 field */
export type DebugRunProblem = Schemas['DebugRunProblem'];

export type ConfirmationDecisionIn = Schemas['ConfirmationDecisionIn'];
export type HumanInputSubmitIn = Schemas['HumanInputSubmitIn'];
export type PendingOut = Schemas['PendingOut'];

export const RUNS_PATH = '/admin/v1/runs';

/** 运行下的路径：runPath(id, '/steps') → /admin/v1/runs/{id}/steps */
export function runPath(runId: string, suffix = ''): string {
  return `${RUNS_PATH}/${encodeURIComponent(runId)}${suffix}`;
}

/** 事件流的完整地址（含接口基址），交给 chat-ui 的 openEventStream */
export function runEventsUrl(runId: string): string {
  const base = (apiConfig.baseUrl ?? '').replace(/\/$/, '');
  return `${base}${runPath(runId, '/events')}`;
}

// ---------------------------------------------------------------- 调试运行

/** 要 edit；返回 202 { run_id, debug_session_id }，之后订阅 runEventsUrl(run_id) */
export async function createDebugRun(
  agentId: string,
  body: DebugRunCreateIn,
): Promise<DebugRunCreatedOut> {
  const { data } = await requestWithMeta<DebugRunCreatedOut>(agentPath(agentId, '/debug-runs'), {
    method: 'POST',
    body,
  });
  return data;
}

/** 要 edit；只有自己的调试运行，新的在前 */
export async function listDebugRuns(
  agentId: string,
  query: DebugRunListQuery = {},
  signal?: AbortSignal,
): Promise<CursorPage<DebugRunListItem>> {
  const page = await api.request<Schemas['CursorPage_DebugRunListItem_']>(
    agentPath(agentId, '/debug-runs'),
    { query, signal },
  );
  return toCursorPage(page);
}

// ---------------------------------------------------------------- 运行

/** 发起人，或对智能体有 logs；没有时返回 404 RUN_NOT_FOUND */
export function getRun(runId: string, signal?: AbortSignal): Promise<RunOut> {
  return api.request<RunOut>(runPath(runId), { signal });
}

/** 返回 202；运行在收到 run.end（status = cancelled）时才算停下 */
export async function cancelRun(runId: string): Promise<void> {
  await api.request<unknown>(runPath(runId, '/cancel'), { method: 'POST' });
}

/** 全部步骤，按开始时间排序（不分页） */
export function listRunSteps(runId: string, signal?: AbortSignal): Promise<RunStepOut[]> {
  return api.request<RunStepOut[]>(runPath(runId, '/steps'), { signal });
}

/** 一个步骤的完整输入输出；没有时返回 404 RUN_STEP_NOT_FOUND */
export function getRunStep(
  runId: string,
  stepId: string,
  signal?: AbortSignal,
): Promise<RunStepDetailOut> {
  return api.request<RunStepDetailOut>(runPath(runId, `/steps/${encodeURIComponent(stepId)}`), {
    signal,
  });
}

/**
 * 产出文件的下载地址；runId 是正在看的那次运行，它的子运行产出的文件也能取。
 * 404 RUN_FILE_NOT_FOUND，过了保留期是 410 RUN_FILE_EXPIRED。
 */
export function getRunFile(runId: string, fileId: string): Promise<RunFileLinkOut> {
  return api.request<RunFileLinkOut>(runPath(runId, `/files/${encodeURIComponent(fileId)}`));
}

/** 变量池的预览：sys、conv 和各节点（开始节点的键是 start）；值超长时截断，truncated 为真 */
export function getRunVariables(runId: string, signal?: AbortSignal): Promise<RunVariablesOut> {
  return api.request<RunVariablesOut>(runPath(runId, '/variables'), { signal });
}

// ---------------------------------------------------------------- 待处理项（M2.3）

/**
 * 只有发起人能处理；返回剩下的待处理项，为空表示都处理完了、运行已经恢复。
 * 409 RUN_NOT_PAUSED、PENDING_ITEM_NOT_FOUND：已超时或在别处处理过。
 */
export function submitConfirmations(
  runId: string,
  decisions: ConfirmationDecisionIn[],
): Promise<PendingOut> {
  return api.request<PendingOut>(runPath(runId, '/confirmations'), {
    method: 'POST',
    body: { decisions },
  });
}

/**
 * 同上；values 不符合表单时 400 HUMAN_INPUT_INVALID。走 requestWithMeta：
 * 错误落在某个字段上时扩展成员带 field，用 problemExtensions(error).field 取。
 */
export async function submitHumanInput(
  runId: string,
  body: HumanInputSubmitIn,
): Promise<PendingOut> {
  const { data } = await requestWithMeta<PendingOut>(runPath(runId, '/human-inputs'), {
    method: 'POST',
    body,
  });
  return data;
}
