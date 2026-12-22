import { problemCode } from '@agent-platform/api-client';
import { initialRunState, type RunState } from '@agent-platform/chat-ui';
import { computed, proxyRefs, type Ref, ref, shallowRef, watch } from 'vue';
import { cancelRun } from '@/api/agentRuns';
import { showProblem } from '@/api/problem';
import type { DraftEditor } from '@/workflow/editor/context';
import {
  type InputProblem,
  type LaunchResult,
  postRun,
  reportRunError,
  reportStartError,
  type RunRequest,
} from './debugLaunch';
import type { InputValues } from './inputForm';
import { isTerminalStatus } from './runFormat';
import { type PendingHost, type RunStream, useRunStream } from './useRunStream';

export type { InputProblem, LaunchResult, RunRequest } from './debugLaunch';

/** 运行结束时存下了变量池（agent-v1.md 第 17 节）；被巡检标为中断的没有 */
const POOLED_STATUSES: ReadonlySet<string> = new Set(['succeeded', 'failed', 'cancelled']);

/** 一次运行：对话的一轮、任务的一次，或从画布发起的单节点试跑、从这里运行 */
export interface DebugTurn {
  readonly key: number;
  /** 怎么发起的；重试时原样再发 */
  readonly request: RunRequest;
  readonly runId: string;
  /** 正订阅的那一轮随事件更新，之前的停在换轮时 */
  readonly state: RunState;
}

/**
 * 调试会话（不要解构，直接用 session.turns、session.running）。
 * 待处理项的几个方法（PendingHost）作用在最后一次上：只有它可能停着等处理。
 */
export interface DebugSession extends PendingHost {
  /** 本会话的各次运行，旧的在前 */
  readonly turns: readonly DebugTurn[];
  /** 正在 flush、发起 */
  readonly starting: boolean;
  /** 最后一次还没结束 */
  readonly running: boolean;
  /** 已请求停止，等 run.end */
  readonly stopping: boolean;
  /** 最后一次的事件流断开时的说明 */
  readonly failure: string;
  /** 完整运行的 RUN_INPUT_INVALID，标在开始节点的输入下 */
  readonly inputProblem: InputProblem | null;
  /** 最近一次已结束、存下了变量池的运行（成功、失败、已停止）：单节点试跑从它先填 */
  readonly lastEnded: DebugTurn | null;
  /** 同上，但不算单节点试跑（只跑了一个节点，上游都没有结果）：「从这里运行」的基准 */
  readonly baseRun: DebugTurn | null;
  /** 完整运行；没发起（草稿没存上、接口拒绝）时为 false */
  start(inputs: InputValues): Promise<boolean>;
  /** 单节点试跑、从这里运行：接口错误交给调用方，草稿没存上、412 冲突已在这里处理 */
  launch(request: RunRequest): Promise<LaunchResult>;
  /** 用最后一次的方式和输入再发一次，换掉最后一次 */
  retry(): Promise<boolean>;
  stop(): Promise<void>;
  /** 新会话：清空各轮，丢掉 debug_session_id，下一轮由服务端新建 */
  reset(): void;
  /** 重新订阅最后一次的事件流：从头重放，再按 GET /runs/{id} 去掉已经处理过的待处理项 */
  reconnect(): void;
  clearInputProblem(): void;
}

/** 本会话的各次运行：正订阅的那一次的状态取事件流的，换的时候把它停在当时 */
function createTurns(stream: RunStream) {
  const entries = shallowRef<readonly DebugTurn[]>([]);
  const activeKey = ref<number | null>(null);
  let nextKey = 1;

  const turns = computed<readonly DebugTurn[]>(() =>
    entries.value.map((turn) =>
      turn.key === activeKey.value && stream.state ? { ...turn, state: stream.state } : turn,
    ),
  );
  const active = computed(() => turns.value.find((turn) => turn.key === activeKey.value) ?? null);

  /** 新的一次；replace 时换掉最后一次（重试） */
  function begin(runId: string, request: RunRequest, replace: boolean): void {
    // 先取出各次此刻的状态，再换流
    const settled = replace ? turns.value.slice(0, -1) : turns.value;
    const key = nextKey;
    nextKey += 1;
    entries.value = [...settled, { key, request, runId, state: initialRunState() }];
    activeKey.value = key;
    stream.open(runId);
  }

  function clear(): void {
    stream.close();
    entries.value = [];
    activeKey.value = null;
  }

  return { turns, active, begin, clear };
}

/** 停止：POST /runs/{id}/cancel 返回 202 以后，等 run.end（cancelled）才算停下 */
function createStop(runId: () => string | undefined, running: Readonly<Ref<boolean>>) {
  const stopping = ref(false);
  watch(running, (value) => {
    stopping.value = value && stopping.value;
  });

  async function stop(): Promise<void> {
    const id = runId();
    if (!id || !running.value || stopping.value) {
      return;
    }
    stopping.value = true;
    try {
      await cancelRun(id);
    } catch (error) {
      stopping.value = false;
      // 已经结束的不用提示，run.end 马上就到
      if (problemCode(error) !== 'RUN_ALREADY_ENDED') {
        showProblem(error);
      }
    }
  }

  return { stopping, stop };
}

/** 存下了变量池的运行里最近的一次；singleNode 为假时不算单节点试跑 */
function latestPooled(turns: readonly DebugTurn[], singleNode: boolean): DebugTurn | null {
  return (
    turns.findLast(
      (turn) =>
        POOLED_STATUSES.has(turn.state.status) &&
        (singleNode || turn.request.mode !== 'single_node'),
    ) ?? null
  );
}

type Turns = ReturnType<typeof createTurns>;

/** 发起：同一时间只有一次；debug_session_id 用上一次返回的 */
function createLauncher(
  agentId: string,
  editor: DraftEditor,
  turns: Turns,
  running: Readonly<Ref<boolean>>,
) {
  const starting = ref(false);
  const inputProblem = shallowRef<InputProblem | null>(null);
  let sessionId: string | null = null;

  async function launch(request: RunRequest, replace = false): Promise<LaunchResult> {
    if (starting.value || running.value) {
      return { status: 'busy' };
    }
    starting.value = true;
    inputProblem.value = null;
    try {
      const outcome = await postRun({ agentId, editor, sessionId }, request);
      if (typeof outcome === 'string') {
        return { status: outcome };
      }
      sessionId = outcome.debug_session_id;
      turns.begin(outcome.run_id, request, replace);
      return { status: 'started', runId: outcome.run_id };
    } catch (error) {
      return { status: 'failed', error };
    } finally {
      starting.value = false;
    }
  }

  /** 发起并处理错误：完整运行的输入错误标在表单上，其余方式的按错误码提示 */
  async function run(request: RunRequest, replace: boolean): Promise<boolean> {
    const result = await launch(request, replace);
    if (result.status === 'failed' && request.mode === 'full') {
      inputProblem.value = reportStartError(result.error, editor);
    } else if (result.status === 'failed') {
      reportRunError(result.error, editor);
    }
    return result.status === 'started';
  }

  /** 新会话：下一次由服务端新建 */
  function forget(): void {
    sessionId = null;
    inputProblem.value = null;
  }

  return { starting, inputProblem, launch, run, forget };
}

/**
 * 调试运行（admin-agent-v1.md 第 5.1、5.6 节）：flush → POST /agents/{id}/debug-runs → 订阅 run_id 的事件流。
 * debug_session_id 只存在内存里；单节点试跑、从这里运行也在这个会话里（后端不把它们算作对话的一轮）。
 * 在调试面板的 setup 里调用。
 */
export function useDebugSession(agentId: string, editor: DraftEditor): DebugSession {
  const stream = useRunStream();
  const turns = createTurns(stream);
  const running = computed(
    () => stream.connected && !isTerminalStatus(turns.active.value?.state.status),
  );
  const { stopping, stop } = createStop(() => turns.active.value?.runId, running);
  const launcher = createLauncher(agentId, editor, turns, running);

  function retry(): Promise<boolean> {
    const last = turns.turns.value.at(-1);
    return last ? launcher.run(last.request, true) : Promise.resolve(false);
  }

  // 关了流 running 就为假，stopping 跟着清掉
  function reset(): void {
    turns.clear();
    launcher.forget();
  }

  function reconnect(): void {
    const active = turns.active.value;
    if (active) {
      stream.open(active.runId);
      void stream.syncPending();
    }
  }

  return proxyRefs({
    turns: turns.turns,
    starting: launcher.starting,
    running,
    stopping,
    failure: computed(() => stream.failure),
    inputProblem: launcher.inputProblem,
    lastEnded: computed(() => latestPooled(turns.turns.value, true)),
    baseRun: computed(() => latestPooled(turns.turns.value, false)),
    start: (inputs: InputValues) => launcher.run({ mode: 'full', inputs }, false),
    launch: (request: RunRequest) => launcher.launch(request),
    retry,
    stop,
    reset,
    reconnect,
    clearInputProblem: () => {
      launcher.inputProblem.value = null;
    },
    replacePending: stream.replacePending,
    dismissPending: stream.dismissPending,
    syncPending: stream.syncPending,
  });
}
