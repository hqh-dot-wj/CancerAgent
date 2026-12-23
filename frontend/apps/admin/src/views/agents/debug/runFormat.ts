import { EMPTY_VALUE } from '@agent-platform/shared';
import type { RunErrorCode, RunStatus, RunStepOut, StepStatus } from '@/api/agentRuns';
import type { StatusTone } from '@/components/common/types';
import type { CanvasNodeStatus } from '@/workflow/canvas/runBridge';

/**
 * 运行和步骤的显示规则（admin-agent-v1.md 第 5.3、5.5 节）：状态的颜色、运行错误码表、步骤的排列、
 * 值的格式。纯函数；要用文案的在 runText.ts。
 */

/**
 * 运行、步骤（接口）、画布上节点（事件归并，另有沿用）的状态合在一起：短词都在 agentRuns.status.<状态>。
 * cancelled 对运行是用户停止，对步骤和节点是运行停止或出错时被打断的那些，都写「已停止」；
 * reused 是从这里往下跑时沿用基准运行结果的节点，写「沿用」。
 */
export type AnyRunStatus = RunStatus | StepStatus | CanvasNodeStatus;

export const STATUS_TONE: Readonly<Record<AnyRunStatus, StatusTone>> = {
  queued: 'info',
  running: 'primary',
  paused: 'warning',
  succeeded: 'success',
  failed: 'danger',
  skipped: 'info',
  cancelled: 'info',
  interrupted: 'danger',
  reused: 'info',
};

// 变量值超过这么多行或字符时折叠
const FOLD_LINES = 6;
const FOLD_CHARS = 400;

const TERMINAL_STATUSES: ReadonlySet<string> = new Set([
  'succeeded',
  'failed',
  'cancelled',
  'interrupted',
]);

/** 运行的终态：之后不会再有事件（agent-v1.md 5.1） */
export function isTerminalStatus(status: string | null | undefined): boolean {
  return typeof status === 'string' && TERMINAL_STATUSES.has(status);
}

const RUN_ERROR_CODE_FLAGS: Record<RunErrorCode, true> = {
  NODE_TIMEOUT: true,
  RUN_TIMEOUT: true,
  NODE_LIMIT_EXCEEDED: true,
  TOKEN_LIMIT_EXCEEDED: true,
  STEP_LIMIT_EXCEEDED: true,
  MODEL_UNAVAILABLE: true,
  MODEL_ERROR: true,
  OUTPUT_INVALID: true,
  CLASSIFIER_NO_MATCH: true,
  RETRIEVAL_FAILED: true,
  TOOL_FAILED: true,
  TOOL_TIMEOUT: true,
  TOOL_REJECTED: true,
  HTTP_FAILED: true,
  HTTP_TARGET_NOT_ALLOWED: true,
  REPUBLISH_REQUIRED: true,
  TOOL_UNAVAILABLE: true,
  TOOL_ARGUMENTS_INVALID: true,
  SUBFLOW_FAILED: true,
  ITERATION_TOO_MANY_ITEMS: true,
  CODE_FAILED: true,
  CODE_TIMEOUT: true,
  CODE_RESOURCE_LIMIT: true,
  CODE_OUTPUT_INVALID: true,
  SANDBOX_UNAVAILABLE: true,
  PAUSE_UNSUPPORTED: true,
  END_NOT_REACHED: true,
  INTERRUPTED: true,
  INTERNAL_ERROR: true,
};
/**
 * 生成类型里的全部运行错误码。用 Record 写：后端加了错误码、跑过 make gen-api 后这里编译不过，
 * 文案测试据此保证每个码都有 agentRuns.errorCodes.<CODE>。
 */
export const RUN_ERROR_CODES = Object.keys(RUN_ERROR_CODE_FLAGS) as RunErrorCode[];

/** 有内容可显示：预览、输出里的 null、空串不算 */
export function hasValue(value: unknown): boolean {
  return value !== undefined && value !== null && value !== '';
}

/** 对象和数组：按格式化的 JSON 显示，用等宽字体 */
export function isStructured(value: unknown): boolean {
  return typeof value === 'object' && value !== null;
}

/** 输出、步骤的输入输出：字符串原样（保留换行），其余按格式化的 JSON；没有值时为占位符 */
export function formatValue(value: unknown): string {
  if (!hasValue(value)) {
    return EMPTY_VALUE;
  }
  if (typeof value === 'string') {
    return value;
  }
  return JSON.stringify(value, null, 2) ?? String(value);
}

/** 长值折叠：超过 FOLD_LINES 行或 FOLD_CHARS 个字符时只留开头，接上省略号；folded 表示截掉过 */
export function foldText(text: string): { text: string; folded: boolean } {
  const lines = text.split('\n');
  if (lines.length <= FOLD_LINES && text.length <= FOLD_CHARS) {
    return { text, folded: false };
  }
  return { text: `${lines.slice(0, FOLD_LINES).join('\n').slice(0, FOLD_CHARS)}…`, folded: true };
}

function pad(value: number): string {
  return String(value).padStart(2, '0');
}

/** 步骤的开始时间只显示时分秒（浏览器时区），如 10:00:01；日期看运行详情顶部的开始时间 */
export function clockTime(value: string | null | undefined): string {
  const date = value ? new Date(value) : null;
  if (!date || Number.isNaN(date.getTime())) {
    return EMPTY_VALUE;
  }
  return [date.getHours(), date.getMinutes(), date.getSeconds()].map(pad).join(':');
}

/** 步骤表的一行：depth 是容器的层数，容器内的步骤缩进在容器的步骤下面 */
export type StepRow = RunStepOut & { readonly depth: number };

/**
 * 步骤按接口给的开始时间排；带 parent_step_id 的挪到父步骤下面（每轮一行，按原来的先后）。
 * 父步骤不在列表里时当作顶层。
 */
export function orderSteps(steps: readonly RunStepOut[]): StepRow[] {
  const ids = new Set(steps.map((step) => step.id));
  const children = new Map<string, RunStepOut[]>();
  const roots: RunStepOut[] = [];
  for (const step of steps) {
    const parent = step.parent_step_id;
    if (parent && parent !== step.id && ids.has(parent)) {
      children.set(parent, [...(children.get(parent) ?? []), step]);
    } else {
      roots.push(step);
    }
  }
  const rows: StepRow[] = [];
  const placed = new Set<string>();
  const place = (step: RunStepOut, depth: number): void => {
    // 数据有环时只放一次，免得无限递归
    if (placed.has(step.id)) {
      return;
    }
    placed.add(step.id);
    rows.push({ ...step, depth });
    (children.get(step.id) ?? []).forEach((child) => place(child, depth + 1));
  };
  roots.forEach((step) => place(step, 0));
  // 父子成环、谁都不是顶层的，补在最后
  steps.forEach((step) => place(step, 0));
  return rows;
}
