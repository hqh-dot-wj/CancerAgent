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
 * 收到 run.end 或 run.error 时，还在 running、paused 的节点由归并改成 cancelled。
 * 暂停的节点（node.end 的 status 为 paused）恢复时，引擎对同一个 step_id 再发一次 node.start。
 */
export type NodeRunStatus = 'running' | 'succeeded' | 'failed' | 'skipped' | 'paused' | 'cancelled';

/**
 * 工具调用的状态（M2.3）：
 * - running：tool.call 到了（引擎决定调用时就发，要确认的在暂停之前发），tool.result 还没到；
 * - pending：节点暂停时还没有结果的调用，在等确认；
 * - succeeded、failed、rejected、timeout 取自 tool.result（确认被拒、确认超时都是 rejected）；
 * - 节点结束（不是暂停）或运行结束时还没有结果的：在跑的记 cancelled（已停止），
 *   等确认的记 skipped（未执行：同一轮前面的调用让节点失败了，它不会再执行，也不会有 tool.result）。
 */
export type ToolCallStatus =
  'running' | 'pending' | 'succeeded' | 'failed' | 'rejected' | 'timeout' | 'cancelled' | 'skipped';

/**
 * 技能的一次调用（store-v1.md 10.2）：激活说明、读文件、运行脚本。读文件时有路径，运行时有脚本名，
 * 没有的为 null
 */
export interface SkillCallState {
  readonly action: Schemas['SkillCallData']['action'];
  /** 技能名 */
  readonly name: string;
  readonly path: string | null;
  readonly script: string | null;
}

/** 节点里的一次工具调用：tool.call、tool.result 按 call_id 配对 */
export interface ToolCallState {
  readonly callId: string;
  /** tool.result 比 tool.call 先到时还不知道；智能体工具（M2.4）没有这两项 */
  readonly bindingId: string | null;
  readonly operation: string | null;
  /** 智能体工具调的目标智能体；工具调用为 null */
  readonly agentId: string | null;
  /** 智能体工具的子运行，tool.result 带来；步骤在子运行里看 */
  readonly childRunId: string | null;
  /** 技能的调用；别的调用为 null */
  readonly skill: SkillCallState | null;
  readonly argumentsPreview: unknown;
  readonly status: ToolCallStatus;
  readonly elapsedMs: number | null;
  readonly resultPreview: unknown;
}

/**
 * 容器里的节点（迭代、循环，M2.4）的轮次：每轮一个步骤，node.start、node.end 带 iteration_index、
 * iteration_total、parent_step_id。并行迭代时几轮同时在跑
 */
export interface NodeRoundState {
  /** 显示的那一轮的序号（从 0 起）：有轮还在跑时是最近开始的一轮，都结束了是最后结束的一轮 */
  readonly index: number;
  /** 迭代的总项数；循环为 null */
  readonly total: number | null;
  /** 容器的步骤 */
  readonly parentStepId: string | null;
  /** 还在跑的轮的步骤 id */
  readonly running: readonly string[];
}

export interface NodeRunState {
  /** 容器里的节点：有一轮还在跑就是 running，都结束了取最后结束的一轮 */
  readonly status: NodeRunStatus;
  /** 跳过的节点没有 node.start，只有 node.end；工具事件比 node.start 先到时为 null */
  readonly stepId: string | null;
  readonly elapsedMs: number | null;
  readonly tokens: { readonly input: number; readonly output: number } | null;
  readonly error: { readonly code: string; readonly message: string } | null;
  /** 这一步里的工具调用，按第一次出现的顺序；恢复（同一个 step_id 的 node.start）时保留 */
  readonly toolCalls: readonly ToolCallState[];
  /** 只有容器里的节点有（M2.4） */
  readonly round?: NodeRoundState;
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
  /** 按 item_id 去重；有它时运行是 paused，之后收到别的事件说明已经恢复，整批清掉 */
  readonly pending: readonly PendingItem[];
  /** 事件流里到过的待处理项 */
  readonly seenItems: ReadonlySet<string>;
  /** 已知处理过的待处理项（自己提交的、接口说已经不在的）：重放到它们时不再加回来 */
  readonly handledItems: ReadonlySet<string>;
  /**
   * 接口给的这一批（replacePending）：流里的这一批恢复之前，不在其中的待处理项都是处理过的；
   * 流还没重放到这一批时，更早那几批的恢复不清掉它
   */
  readonly serverItems: ReadonlySet<string> | null;
  readonly usage: RunUsage | null;
  readonly elapsedMs: number | null;
  readonly error: RunError | null;
  /** 处理过的事件 id：断线续传补发、刷新后重放的同一条只算一次 */
  readonly seenIds: ReadonlySet<string>;
  /** 最后一个事件的 id，重连时带上 */
  readonly lastEventId: string | null;
}
