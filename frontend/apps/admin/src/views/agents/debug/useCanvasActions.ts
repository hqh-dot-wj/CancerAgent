import { problemCode, ProblemDetailError } from '@agent-platform/api-client';
import { ElMessage } from 'element-plus';
import { computed, onBeforeUnmount, onMounted, type Ref, shallowRef } from 'vue';
import { problemMessage } from '@/api/problem';
import { confirmed } from '@/components/common/confirm';
import { i18n } from '@/plugins/i18n';
import { useRunBridge } from '@/workflow/canvas/runBridge';
import type { DraftEditor } from '@/workflow/editor/context';
import { reportRunError } from './debugLaunch';
import type { DebugSession } from './useDebugSession';

/** 正在打开的单节点试跑弹窗：每次「试跑」换一个 key，弹窗重新挂载、重新取引用 */
export interface NodeTest {
  readonly key: number;
  readonly nodeId: string;
}

export interface CanvasActionsOptions {
  readonly session: DebugSession;
  readonly editor: DraftEditor;
  /** 有 edit、草稿已加载、不是只读 */
  readonly ready: Readonly<Ref<boolean>>;
  /** 从画布发起了运行（含提示里的「完整运行」）：调试面板切回对话、任务页，看得到这次运行 */
  onLaunched(): void;
}

function isStartNode(editor: DraftEditor, nodeId: string): boolean {
  const nodes = editor.graph.value?.nodes ?? [];
  return nodes.some((node) => node.id === nodeId && node.type === 'start');
}

/** BASE_RUN_INCOMPATIBLE：按错误码文案提示（detail 写的是哪一条不满足），确认后完整运行 */
function confirmFullRun(error: unknown): Promise<boolean> {
  const t = i18n.global.t;
  const text = problemMessage(error);
  const detail = error instanceof ProblemDetailError ? (error.problem.detail ?? '') : '';
  return confirmed({
    title: t('agentRuns.canvas.runFrom'),
    message:
      detail && detail !== text ? t('agentRuns.canvas.incompatible', { text, detail }) : text,
    confirmText: t('agentRuns.canvas.fullRun'),
  });
}

/** 用会话里最近一次完整运行的输入（对话型含问题）再完整跑一遍 */
async function fullRun(options: CanvasActionsOptions): Promise<void> {
  const { session } = options;
  const full = session.turns.findLast((turn) => turn.request.mode === 'full');
  const inputs = full?.request.mode === 'full' ? full.request.inputs : {};
  if (await session.start({ ...inputs })) {
    options.onLaunched();
  }
}

/** 从这里运行：BASE_RUN_INCOMPATIBLE 时确认后改为完整运行，其他失败交给 reportRunError */
async function runFromBase(
  options: CanvasActionsOptions,
  nodeId: string,
  baseRunId: string,
): Promise<void> {
  const result = await options.session.launch({ mode: 'from_node', nodeId, baseRunId });
  if (result.status === 'started') {
    options.onLaunched();
  } else if (result.status === 'failed' && problemCode(result.error) === 'BASE_RUN_INCOMPATIBLE') {
    if (await confirmFullRun(result.error)) {
      await fullRun(options);
    }
  } else if (result.status === 'failed') {
    reportRunError(result.error, options.editor);
  }
}

/**
 * 画布上的「试跑」「从这里运行」（admin-agent-v1.md 第 5.6 节、第 15 节的桥）：调试面板挂载时登记到桥上，
 * 卸载时注销。能不能点：有 edit、草稿可编辑、没有在跑的运行；从这里运行另要会话里有已结束的基准运行。
 * - 试跑：打开 SingleNodeDialog（testing 有值时），开始节点不能试跑；
 * - 从这里运行：base_run_id 取 session.baseRun；400 BASE_RUN_INCOMPATIBLE 时提示，附「完整运行」，
 *   用会话里最近一次完整运行的输入（对话型含问题）再跑一遍。
 */
export function useCanvasActions(options: CanvasActionsOptions) {
  const { session, editor } = options;
  const bridge = useRunBridge();
  const testing = shallowRef<NodeTest | null>(null);
  let seq = 0;

  const canTest = computed(() => options.ready.value && !session.running && !session.starting);
  const canRunFrom = computed(() => canTest.value && session.baseRun !== null);

  function testNode(nodeId: string): void {
    if (!canTest.value) {
      return;
    }
    if (isStartNode(editor, nodeId)) {
      ElMessage.warning(i18n.global.t('errors.DEBUG_NODE_INVALID'));
      return;
    }
    seq += 1;
    testing.value = { key: seq, nodeId };
  }

  async function runFrom(nodeId: string): Promise<void> {
    const base = session.baseRun;
    if (canRunFrom.value && base) {
      await runFromBase(options, nodeId, base.runId);
    }
  }

  let unregister: (() => void) | undefined;
  onMounted(() => {
    unregister = bridge?.register({
      testNode,
      runFrom: (nodeId) => void runFrom(nodeId),
      canTest,
      canRunFrom,
    });
  });
  onBeforeUnmount(() => unregister?.());

  return {
    testing,
    canTest,
    canRunFrom,
    closeTest: () => {
      testing.value = null;
    },
  };
}
