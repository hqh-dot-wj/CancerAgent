import {
  problemCode,
  ProblemDetailError,
  problemExtensions,
  problemIssues,
} from '@agent-platform/api-client';
import { ElMessage } from 'element-plus';
import { createDebugRun, type DebugRunCreatedOut, type DebugRunCreateIn } from '@/api/agentRuns';
import { problemMessage, showProblem } from '@/api/problem';
import { i18n } from '@/plugins/i18n';
import type { DraftEditor } from '@/workflow/editor/context';
import type { InputValues } from './inputForm';

/**
 * 发起调试运行（admin-agent-v1.md 第 5.1、5.6 节）：editor.flush() → 用 meta.revision 发
 * POST /agents/{id}/debug-runs；412 时再 flush 一次重发，还是 412 就按冲突处理（第 3.2 节）。
 * 其余接口错误抛给调用方，由它决定标在表单上还是提示。
 */

const HTTP_PRECONDITION_FAILED = 412;

/**
 * 一次运行怎么发起（draft_revision、debug_session_id 发起时再填）：
 * - full：开始节点的输入（对话型含 query）；
 * - single_node：只跑 nodeId 一个节点，nodeInputs 的键是「节点 id.输出名」；
 * - from_node：沿用 baseRunId 的变量池，从 nodeId 往下跑。
 */
export type RunRequest =
  | { readonly mode: 'full'; readonly inputs: Readonly<InputValues> }
  | {
      readonly mode: 'single_node';
      readonly nodeId: string;
      readonly nodeInputs: Readonly<InputValues>;
    }
  | { readonly mode: 'from_node'; readonly nodeId: string; readonly baseRunId: string };

/** 400 RUN_INPUT_INVALID：field 是出错的输入（开始节点的字段名，单节点试跑时是 node_inputs 的键） */
export interface InputProblem {
  readonly field: string | null;
  readonly message: string;
}

/**
 * 发起的结果：
 * - busy：正在发起或还有运行没结束，什么也没做；
 * - not_saved：草稿没存上，已提示；
 * - conflict：412 两次，已交给编辑器弹冲突框；
 * - failed：其余接口错误，交给调用方。
 */
export type LaunchResult =
  | { readonly status: 'started'; readonly runId: string }
  | { readonly status: 'busy' | 'not_saved' | 'conflict' }
  | { readonly status: 'failed'; readonly error: unknown };

export interface LaunchContext {
  readonly agentId: string;
  readonly editor: DraftEditor;
  readonly sessionId: string | null;
}

type PostOutcome = DebugRunCreatedOut | 'not_saved' | 'conflict';

/** 请求体：from_node 归入基准运行的调试会话，不带 debug_session_id；后两种不带 inputs */
export function requestBody(
  request: RunRequest,
  revision: number,
  sessionId: string | null,
): DebugRunCreateIn {
  switch (request.mode) {
    case 'single_node':
      return {
        draft_revision: revision,
        debug_session_id: sessionId,
        mode: 'single_node',
        node_id: request.nodeId,
        node_inputs: request.nodeInputs,
      };
    case 'from_node':
      return {
        draft_revision: revision,
        mode: 'from_node',
        node_id: request.nodeId,
        base_run_id: request.baseRunId,
      };
    default:
      return {
        draft_revision: revision,
        debug_session_id: sessionId,
        inputs: request.inputs,
        mode: 'full',
      };
  }
}

/** flush 后用最新的 revision 发；草稿没存上时不发 */
async function postOnce(ctx: LaunchContext, request: RunRequest): Promise<PostOutcome> {
  const saved = await ctx.editor.flush();
  const revision = ctx.editor.meta.value?.revision;
  if (!saved || revision === undefined) {
    ElMessage.warning(i18n.global.t('agentRuns.debug.notSaved'));
    return 'not_saved';
  }
  return createDebugRun(ctx.agentId, requestBody(request, revision, ctx.sessionId));
}

function isPreconditionFailed(error: unknown): boolean {
  return error instanceof ProblemDetailError && error.problem.status === HTTP_PRECONDITION_FAILED;
}

/** 412：草稿在别处（另一个标签页）存过，再 flush 一次重发；还是 412 就按冲突处理 */
export async function postRun(ctx: LaunchContext, request: RunRequest): Promise<PostOutcome> {
  try {
    return await postOnce(ctx, request);
  } catch (error) {
    if (!isPreconditionFailed(error)) {
      throw error;
    }
  }
  try {
    return await postOnce(ctx, request);
  } catch (error) {
    if (!isPreconditionFailed(error)) {
      throw error;
    }
    ctx.editor.reportConflict();
    return 'conflict';
  }
}

/** RUN_INPUT_INVALID 的字段（扩展成员 field）和说明；不是这个错误时为 null */
export function inputProblemOf(error: unknown): InputProblem | null {
  if (problemCode(error) !== 'RUN_INPUT_INVALID') {
    return null;
  }
  const { field } = problemExtensions(error);
  const detail = error instanceof ProblemDetailError ? (error.problem.detail ?? '') : '';
  return {
    field: typeof field === 'string' && field !== '' ? field : null,
    message: detail || problemMessage(error),
  };
}

/** GRAPH_INVALID 打开问题列表（调试按调试人的权限查资源，问题可能比保存时多）；其余按错误码提示 */
export function reportRunError(error: unknown, editor: DraftEditor): void {
  const issues = problemIssues(error);
  if (problemCode(error) === 'GRAPH_INVALID' && issues.length > 0) {
    editor.showIssues(issues);
    return;
  }
  // 429 DEBUG_RUN_LIMIT、400 DEBUG_NODE_INVALID 等：errors.<CODE> 的文案
  showProblem(error);
}

/** 完整运行发起失败：RUN_INPUT_INVALID 返回要标在输入字段下的说明，其余同 reportRunError */
export function reportStartError(error: unknown, editor: DraftEditor): InputProblem | null {
  const problem = inputProblemOf(error);
  if (!problem) {
    reportRunError(error, editor);
  }
  return problem;
}
