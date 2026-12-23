import type { ToolCallState } from '@agent-platform/chat-ui';
import type { StatusTone } from '@/components/common/types';

/**
 * 步骤里的工具调用（admin-agent-v1.md 第 17 节，结构见 agent-v1.md 第 26 节「步骤详情里的工具调用」）：
 * 智能体节点是 detail.tool_calls（按调用的先后），工具节点是 detail.tool_call（一项），
 * HTTP 请求节点是 detail.http（请求真正发出去了才有）。detail 是后端写的 JSON，逐个字段按类型取，
 * 对不上的当作没有。还在跑的节点用事件流归并出的 toolCalls（chat-ui 的 NodeRunState）。
 * 步骤已经结束、运行已经结束时还在等确认（pending）的调用不会再执行，显示成「未执行」（skipped）。
 * 智能体工具（M2.4，agent-v1.md 第 28.5 节）的调用没有绑定和操作，另带目标智能体 agent_id，结果里带子运行
 * child_run_id。子流程节点的子运行是 detail.child_run_id；错误策略处理过的失败步骤是 detail.error_handling。
 * 代码节点（M3，executor-v1.md 9.4）的 stdout、stderr、traceback 是 detail.code。
 */

export interface ToolCallError {
  readonly code: string;
  readonly message: string;
}

export interface ToolCallView {
  readonly callId: string;
  /** 智能体节点里模型调的函数名；工具节点、事件流里的为 null */
  readonly functionName: string | null;
  /** 智能体工具没有操作 */
  readonly operation: string | null;
  /** 智能体工具调的目标智能体；工具调用为 null */
  readonly agentId: string | null;
  /** 智能体工具的子运行：有结果以后才有 */
  readonly childRunId: string | null;
  /** running、pending、succeeded、failed、rejected、timeout、cancelled、skipped；没有时为空串 */
  readonly status: string;
  readonly elapsedMs: number | null;
  readonly arguments: unknown;
  readonly result: unknown;
  readonly error: ToolCallError | null;
}

export interface HttpCallView {
  readonly method: string;
  /** 去掉查询参数和片段的地址（url_hint） */
  readonly url: string;
  readonly statusCode: number | null;
  readonly elapsedMs: number | null;
}

export const TOOL_CALL_TONE: Readonly<Record<string, StatusTone>> = {
  running: 'primary',
  pending: 'warning',
  succeeded: 'success',
  failed: 'danger',
  rejected: 'warning',
  timeout: 'danger',
  cancelled: 'info',
  skipped: 'info',
};

// 没有真正执行过的调用：耗时没有意义（确认被拒、超时的 elapsed_ms 是 0）
const NOT_RUN: ReadonlySet<string> = new Set(['pending', 'rejected', 'skipped']);

/** 显示耗时：执行过、有耗时的调用 */
export function showsElapsed(call: ToolCallView): boolean {
  return call.elapsedMs !== null && !NOT_RUN.has(call.status);
}

// HTTP 状态码按百位分：2xx 成功，4xx、5xx 失败
const HTTP_CLASS = 100;
const HTTP_OK_CLASS = 2;
const HTTP_ERROR_CLASS = 4;

type Json = Readonly<Record<string, unknown>>;

function recordOf(value: unknown): Json | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Json)
    : null;
}

function textOf(value: unknown): string | null {
  return typeof value === 'string' && value !== '' ? value : null;
}

function numberOf(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function errorOf(value: unknown): ToolCallError | null {
  const error = recordOf(value);
  const code = textOf(error?.code);
  if (!error || !code) {
    return null;
  }
  return { code, message: typeof error.message === 'string' ? error.message : '' };
}

/** 步骤或运行已经结束：还在等确认的不会再执行 */
function statusOf(value: unknown, settled: boolean): string {
  const status = textOf(value) ?? '';
  return settled && status === 'pending' ? 'skipped' : status;
}

function callOf(value: unknown, index: number, settled: boolean): ToolCallView[] {
  const call = recordOf(value);
  if (!call) {
    return [];
  }
  return [
    {
      callId: textOf(call.call_id) ?? String(index),
      functionName: textOf(call.function_name),
      operation: textOf(call.operation),
      agentId: textOf(call.agent_id),
      childRunId: textOf(call.child_run_id),
      status: statusOf(call.status, settled),
      elapsedMs: numberOf(call.elapsed_ms),
      arguments: call.arguments ?? null,
      result: call.result_preview ?? null,
      error: errorOf(call.error),
    },
  ];
}

/**
 * 步骤详情里的工具调用：智能体节点的几次（按发出 tool.call 的先后，没有调用时没有这个键）
 * 加上工具节点的一次（一个步骤只会有其中一种）。settled：步骤已经结束（不在跑、没有停着）或运行已经结束
 */
export function toolCallsOf(detail: Json | null | undefined, settled: boolean): ToolCallView[] {
  const many: unknown[] = Array.isArray(detail?.tool_calls) ? detail.tool_calls : [];
  const one = recordOf(detail?.tool_call);
  return [...many, ...(one ? [one] : [])].flatMap((call, index) => callOf(call, index, settled));
}

export function httpCallOf(detail: Json | null | undefined): HttpCallView | null {
  const http = recordOf(detail?.http);
  if (!http) {
    return null;
  }
  return {
    method: textOf(http.method) ?? '',
    url: textOf(http.url) ?? '',
    statusCode: numberOf(http.status_code),
    elapsedMs: numberOf(http.elapsed_ms),
  };
}

/** 事件流归并出的调用：没有函数名和错误（tool.result 不带） */
export function liveCallViews(calls: readonly ToolCallState[]): ToolCallView[] {
  return calls.map((call) => ({
    callId: call.callId,
    functionName: null,
    operation: call.operation,
    agentId: call.agentId,
    childRunId: call.childRunId,
    status: call.status,
    elapsedMs: call.elapsedMs,
    arguments: call.argumentsPreview,
    result: call.resultPreview,
    error: null,
  }));
}

export function httpTone(statusCode: number | null): StatusTone {
  const kind = statusCode === null ? 0 : Math.floor(statusCode / HTTP_CLASS);
  if (kind === HTTP_OK_CLASS) {
    return 'success';
  }
  return kind >= HTTP_ERROR_CLASS ? 'danger' : 'info';
}

// ---------------------------------------------------------------- 子运行、错误处理（M2.4）

/** 错误策略处理过的失败步骤：按默认值继续（default）、走了失败分支（fail_branch） */
export type ErrorHandling = 'default' | 'fail_branch';

const ERROR_HANDLINGS: readonly ErrorHandling[] = ['default', 'fail_branch'];

/** 子流程节点的子运行（detail.child_run_id，成功、失败都有） */
export function childRunOf(detail: Json | null | undefined): string | null {
  return textOf(detail?.child_run_id);
}

/** 失败步骤怎么处理的（detail.error_handling）；终止运行、没失败时为 null */
export function errorHandlingOf(detail: Json | null | undefined): ErrorHandling | null {
  return ERROR_HANDLINGS.find((item) => item === detail?.error_handling) ?? null;
}

/** 调用里的目标智能体：要取名字的 */
export function agentIdsOf(calls: readonly ToolCallView[]): string[] {
  return calls.flatMap((call) => (call.agentId ? [call.agentId] : []));
}

// ---------------------------------------------------------------- 代码节点（M3）

/** 代码节点的一次执行：stdout、stderr 各存前 8 KiB，截掉过的 truncated 为真；traceback 只在出错时有 */
export interface CodeRunView {
  readonly stdout: string;
  readonly stderr: string;
  readonly stdoutTruncated: boolean;
  readonly stderrTruncated: boolean;
  readonly traceback: string;
}

function stringOf(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

/** 代码节点步骤的 detail.code（executor 执行过才有）；都是脱敏后的 */
export function codeRunOf(detail: Json | null | undefined): CodeRunView | null {
  const code = recordOf(detail?.code);
  if (!code) {
    return null;
  }
  return {
    stdout: stringOf(code.stdout),
    stderr: stringOf(code.stderr),
    stdoutTruncated: code.stdout_truncated === true,
    stderrTruncated: code.stderr_truncated === true,
    traceback: stringOf(code.traceback),
  };
}
