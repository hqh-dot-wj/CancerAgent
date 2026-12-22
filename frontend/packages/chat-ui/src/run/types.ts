import type { components } from '@agent-platform/api-client';

/**
 * 运行状态（admin-agent-v1.md 第 5.3 节）：applyRunEvent 把事件归并成它。后台的调试面板现在用，
 * 前台 M5 复用。事件 data 的类型取自生成的 RunEvent 联合。
 */

type Schemas = components['schemas'];

export type Citation = Schemas['Citation'];
export type PendingItem = Schemas['ToolConfirmationItem'] | Schemas['HumanInputItem'];
export type RunUsage = Schemas['RunUsage'];
export type RunErrorCode = Schemas['RunErrorCode'];
/** SSE 事件的联合：event 是事件名，data 是对应的数据 */
export type RunEventPayload = Schemas['RunEvent'];
export type RunEventName = RunEventPayload['event'];

/** 运行的状态；还没收到 run.start 时为 queued，有待处理项时为 paused（M2.3） */
export type RunStatus =
  'queued' | 'running' | 'paused' | 'succeeded' | 'failed' | 'cancelled' | 'interrupted';

/**
 * 节点的状态。后端取消节点时不发 node.end（库里的步骤记为 cancelled）：
 * 收到 run.end 或 run.error 时，还在 running 的节点由归并改成 cancelled。
 */
export type NodeRunStatus = 'running' | 'succeeded' | 'failed' | 'skipped' | 'paused' | 'cancelled';

export interface NodeRunState {
  readonly status: NodeRunStatus;
  /** 跳过的节点没有 node.start，只有 node.end */
  readonly stepId: string | null;
  readonly elapsedMs: number | null;
  readonly tokens: { readonly input: number; readonly output: number } | null;
  readonly error: { readonly code: string; readonly message: string } | null;
}

/** 一个回复节点的流式文本 */
export interface AnswerSegment {
  readonly nodeId: string;
  readonly text: string;
}

export interface RunError {
  readonly code: RunErrorCode;
  readonly message: string;
  readonly retryable: boolean;
  readonly nodeId: string | null;
}

export interface RunState {
  readonly status: RunStatus;
  /** run.start 带的 */
  readonly runId: string | null;
  /** 按节点 id；同一节点重试或在循环里多次执行时是最后一次 */
  readonly nodes: Readonly<Record<string, NodeRunState>>;
  /** 各回复节点的文本，按第一次出现的顺序 */
  readonly segments: readonly AnswerSegment[];
  /** run.end 的 answer：对话型没收到过 delta（流已过期，只收到合成的终止事件）时用它显示 */
  readonly answer: string | null;
  /** 任务型 run.end 的 outputs */
  readonly outputs: Readonly<Record<string, unknown>> | null;
  /** 按 paragraph_id 去重 */
  readonly citations: readonly Citation[];
  /** 按 item_id 去重 */
  readonly pending: readonly PendingItem[];
  readonly usage: RunUsage | null;
  readonly elapsedMs: number | null;
  readonly error: RunError | null;
  /** 处理过的事件 id：断线续传补发、刷新后重放的同一条只算一次 */
  readonly seenIds: ReadonlySet<string>;
  /** 最后一个事件的 id，重连时带上 */
  readonly lastEventId: string | null;
}
