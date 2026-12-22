import { problemCode, ProblemDetailError, problemIssues } from '@agent-platform/api-client';
import { initialRunState, type RunState } from '@agent-platform/chat-ui';
import { ElMessage } from 'element-plus';
import { computed, proxyRefs, type Ref, ref, shallowRef, watch } from 'vue';
import { cancelRun, createDebugRun, type DebugRunCreatedOut } from '@/api/agentRuns';
import { problemMessage, showProblem } from '@/api/problem';
import { i18n } from '@/plugins/i18n';
import type { DraftEditor } from '@/workflow/editor/context';
import { type InputValues, matchInputField, startFields } from './inputForm';
import { isTerminalStatus } from './runFormat';
import { type RunStream, useRunStream } from './useRunStream';

const HTTP_PRECONDITION_FAILED = 412;

/** 一轮调试：一次运行 */
export interface DebugTurn {
  readonly key: number;
  /** 发出去的输入（对话型含 query）；重试时原样再发 */
  readonly inputs: Readonly<InputValues>;
  readonly runId: string;
  /** 正订阅的那一轮随事件更新，之前的停在换轮时 */
  readonly state: RunState;
}

/** 400 RUN_INPUT_INVALID：field 是要标红的字段名，对不上具体字段时为 null */
export interface InputProblem {
  readonly field: string | null;
  readonly message: string;
}

/** 调试会话（不要解构，直接用 session.turns、session.running） */
export interface DebugSession {
  /** 本会话的各轮，旧的在前 */
  readonly turns: readonly DebugTurn[];
  /** 正在 flush、发起 */
  readonly starting: boolean;
  /** 最后一轮还没结束 */
  readonly running: boolean;
  /** 已请求停止，等 run.end */
  readonly stopping: boolean;
  /** 最后一轮的事件流断开时的说明 */
  readonly failure: string;
  readonly inputProblem: InputProblem | null;
  /** 发起一轮；没发起（草稿没存上、接口拒绝）时为 false */
  start(inputs: InputValues): Promise<boolean>;
  /** 用最后一轮的输入再发一次，换掉最后一轮 */
  retry(): Promise<boolean>;
  stop(): Promise<void>;
  /** 新会话：清空各轮，丢掉 debug_session_id，下一轮由服务端新建 */
  reset(): void;
  /** 重新订阅最后一轮的事件流 */
  reconnect(): void;
  clearInputProblem(): void;
}

interface LaunchContext {
  readonly agentId: string;
  readonly editor: DraftEditor;
  readonly sessionId: string | null;
}

/** flush 后用最新的 revision 发；草稿没存上时不发，返回 null */
async function postOnce(
  ctx: LaunchContext,
  inputs: InputValues,
): Promise<DebugRunCreatedOut | null> {
  const saved = await ctx.editor.flush();
  const revision = ctx.editor.meta.value?.revision;
  if (!saved || revision === undefined) {
    ElMessage.warning(i18n.global.t('agentRuns.debug.notSaved'));
    return null;
  }
  return createDebugRun(ctx.agentId, {
    draft_revision: revision,
    debug_session_id: ctx.sessionId,
    inputs,
    mode: 'full',
  });
}

function isPreconditionFailed(error: unknown): boolean {
  return error instanceof ProblemDetailError && error.problem.status === HTTP_PRECONDITION_FAILED;
}

/** 412：草稿在别处（另一个标签页）存过，再 flush 一次重发；还是 412 就按冲突处理（第 3.2 节） */
async function postRun(
  ctx: LaunchContext,
  inputs: InputValues,
): Promise<DebugRunCreatedOut | null> {
  try {
    return await postOnce(ctx, inputs);
  } catch (error) {
    if (!isPreconditionFailed(error)) {
      throw error;
    }
  }
  try {
    return await postOnce(ctx, inputs);
  } catch (error) {
    if (!isPreconditionFailed(error)) {
      throw error;
    }
    ctx.editor.reportConflict();
    return null;
  }
}

/** 发起失败：GRAPH_INVALID 打开问题列表，RUN_INPUT_INVALID 返回要标在字段下的说明，其余按错误码提示 */
function reportStartError(error: unknown, editor: DraftEditor): InputProblem | null {
  const issues = problemIssues(error);
  if (problemCode(error) === 'GRAPH_INVALID' && issues.length > 0) {
    // 调试按调试人的权限查资源，问题可能比保存时多
    editor.showIssues(issues);
    return null;
  }
  if (problemCode(error) === 'RUN_INPUT_INVALID') {
    const detail = error instanceof ProblemDetailError ? (error.problem.detail ?? '') : '';
    return {
      field: matchInputField(detail, startFields(editor.graph.value)),
      message: detail || problemMessage(error),
    };
  }
  // 429 DEBUG_RUN_LIMIT 等：errors.<CODE> 的文案
  showProblem(error);
  return null;
}

/** 本会话的各轮：正订阅的那一轮的状态取事件流的，换轮时把它停在当时 */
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

  /** 新的一轮；replace 时换掉最后一轮（重试） */
  function begin(runId: string, inputs: InputValues, replace: boolean): void {
    // 先取出各轮此刻的状态，再换流
    const settled = replace ? turns.value.slice(0, -1) : turns.value;
    const key = nextKey;
    nextKey += 1;
    entries.value = [...settled, { key, inputs, runId, state: initialRunState() }];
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

/**
 * 调试运行（admin-agent-v1.md 第 5.1 节）：editor.flush() → 用 meta.revision 发
 * POST /agents/{id}/debug-runs → 订阅 run_id 的事件流。debug_session_id 只存在内存里。
 * 在调试面板的 setup 里调用。
 */
export function useDebugSession(agentId: string, editor: DraftEditor): DebugSession {
  const stream = useRunStream();
  const turns = createTurns(stream);
  const starting = ref(false);
  const inputProblem = shallowRef<InputProblem | null>(null);
  let sessionId: string | null = null;

  const running = computed(
    () => stream.connected && !isTerminalStatus(turns.active.value?.state.status),
  );
  const { stopping, stop } = createStop(() => turns.active.value?.runId, running);

  async function start(inputs: InputValues, replace = false): Promise<boolean> {
    if (starting.value || running.value) {
      return false;
    }
    starting.value = true;
    inputProblem.value = null;
    try {
      const created = await postRun({ agentId, editor, sessionId }, inputs);
      if (created) {
        sessionId = created.debug_session_id;
        turns.begin(created.run_id, inputs, replace);
      }
      return created !== null;
    } catch (error) {
      inputProblem.value = reportStartError(error, editor);
      return false;
    } finally {
      starting.value = false;
    }
  }

  function retry(): Promise<boolean> {
    const last = turns.turns.value.at(-1);
    return last ? start({ ...last.inputs }, true) : Promise.resolve(false);
  }

  // 关了流 running 就为假，stopping 跟着清掉
  function reset(): void {
    turns.clear();
    sessionId = null;
    inputProblem.value = null;
  }

  return proxyRefs({
    turns: turns.turns,
    starting,
    running,
    stopping,
    failure: computed(() => stream.failure),
    inputProblem,
    start: (inputs: InputValues) => start(inputs),
    retry,
    stop,
    reset,
    reconnect: () => turns.active.value && stream.open(turns.active.value.runId),
    clearInputProblem: () => {
      inputProblem.value = null;
    },
  });
}
