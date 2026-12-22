import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  cancelRun,
  createDebugRun,
  getRun,
  listDebugRuns,
  listRunSteps,
  type RunStepOut,
} from '@/api/agentRuns';
import { getNodeRefs } from '@/api/agents';
import { i18n } from '@/plugins/i18n';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import {
  type FakeDraftEditor,
  fakeDraftEditor,
  provideFakeEditor,
  sampleGraph,
} from '@/testing/draftEditor';
import { type CanvasNodeRun, createRunBridge, type RunBridge } from '@/workflow/canvas/runBridge';
import type { AgentKind } from '@/workflow/dsl/types';
import DebugPanel from './DebugPanel.vue';
import { lastStream, resetFakeStreams } from './testing/fakeRunStream';
import { agentOf, listItem, pageOf, problem, runOut, stepOut } from './testing/fixtures';
import { withRunBridge } from './testing/runBridgeHost';

vi.mock('@/api/agentRuns', async (original) => ({
  ...(await original<typeof import('@/api/agentRuns')>()),
  createDebugRun: vi.fn(),
  cancelRun: vi.fn(),
  getRun: vi.fn(),
  listRunSteps: vi.fn(),
  listDebugRuns: vi.fn(),
}));

vi.mock('@/api/agents', async (original) => ({
  ...(await original<typeof import('@/api/agents')>()),
  getNodeRefs: vi.fn(),
}));

vi.mock('@agent-platform/chat-ui', async (original) =>
  (await import('./testing/fakeRunStream')).withFakeStream(await original()),
);

const t = i18n.global.t;
const RUNNING: CanvasNodeRun = { status: 'running', elapsedMs: null, errorCode: null };

interface SetupOptions {
  kind?: AgentKind;
  actions?: string[];
  editor?: FakeDraftEditor;
}

/** 编排页签建桥并 provide，调试面板挂在下面 */
function setup(options: SetupOptions = {}): { bridge: RunBridge; editor: FakeDraftEditor } {
  const kind = options.kind ?? 'task';
  const editor = options.editor ?? fakeDraftEditor({ graph: sampleGraph(kind) });
  const bridge = createRunBridge();
  mount(
    withRunBridge(DebugPanel, bridge),
    { agent: agentOf(kind, options.actions) },
    {},
    { provide: [provideFakeEditor(editor)] },
  );
  return { bridge, editor };
}

/** 沿用的节点，步骤在 sourceRunId 那次运行里 */
function reused(sourceRunId: string): CanvasNodeRun {
  return { status: 'reused', elapsedMs: null, errorCode: null, sourceRunId };
}

function nodesOf(bridge: RunBridge): Record<string, CanvasNodeRun> {
  return Object.fromEntries(bridge.view.value?.nodes ?? []);
}

function messageText(): string {
  return document.querySelector('.el-message')?.textContent ?? '';
}

/** 任务型：填开始节点的 input，点「运行」 */
async function runTask(text: string): Promise<void> {
  const input = document.querySelector<HTMLTextAreaElement>('[name="input"]');
  if (!input) {
    throw new Error('没有开始节点的输入');
  }
  typeInto(input, text);
  await flush();
  findByText(t('agentRuns.debug.run'))?.click();
  await flush();
}

/** 开始、智能体、结束各跑一遍，运行成功 */
function finishRun(): void {
  const stream = lastStream();
  for (const [nodeId, type] of [
    ['start', 'start'],
    ['agent', 'agent'],
    ['end', 'end'],
  ] as const) {
    stream.push('node.start', { node_id: nodeId, node_type: type, step_id: `s-${nodeId}` });
    stream.push('node.end', {
      node_id: nodeId,
      node_type: type,
      step_id: `s-${nodeId}`,
      status: 'succeeded',
      elapsed_ms: 10,
    });
  }
  stream.push('run.end', { status: 'succeeded', outputs: { text: '摘要' }, elapsed_ms: 30 });
}

/** 挂上面板，先完整跑一次（r1）并成功 */
async function setupWithEndedRun(): Promise<RunBridge> {
  const { bridge } = setup();
  await flush();
  await runTask('年假');
  finishRun();
  await flush();
  return bridge;
}

describe('canvas link of the debug panel', () => {
  beforeEach(() => {
    resetFakeStreams();
    vi.mocked(createDebugRun).mockResolvedValue({ run_id: 'r1', debug_session_id: 's1' });
    vi.mocked(cancelRun).mockResolvedValue(undefined);
    vi.mocked(listRunSteps).mockResolvedValue([]);
    // 默认都是完整运行，没有基准
    vi.mocked(getRun).mockImplementation((runId) =>
      Promise.resolve(runOut({ id: runId, kind: 'task' })),
    );
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('registers its actions on mount and takes them back on unmount', async () => {
    const { bridge } = setup();
    const viewer = setup({ actions: ['view'] });
    const readonly = setup({
      editor: fakeDraftEditor({ graph: sampleGraph('task'), readonly: true }),
    });
    await flush();

    expect(bridge.canTest.value).toBe(true);
    // 会话里还没有已结束的运行
    expect(bridge.canRunFrom.value).toBe(false);
    expect(viewer.bridge.canTest.value).toBe(false);
    expect(readonly.bridge.canTest.value).toBe(false);

    unmountAll();
    expect(bridge.canTest.value).toBe(false);
  });

  it('allows the actions only between runs, running from a node after a run has ended', async () => {
    const { bridge } = setup();
    await flush();
    await runTask('年假');
    expect(bridge.canTest.value).toBe(false);
    expect(bridge.canRunFrom.value).toBe(false);

    finishRun();
    await flush();
    expect(bridge.canTest.value).toBe(true);
    expect(bridge.canRunFrom.value).toBe(true);
  });

  it('shows the nodes of the current run while it streams', async () => {
    const { bridge } = setup();
    await flush();
    expect(bridge.view.value).toBeNull();

    await runTask('年假');
    expect(bridge.view.value?.runId).toBe('r1');
    expect(bridge.view.value?.baseRunId).toBeNull();
    const stream = lastStream();
    stream.push('node.start', { node_id: 'start', node_type: 'start', step_id: 's0' });
    stream.push('node.end', {
      node_id: 'start',
      node_type: 'start',
      step_id: 's0',
      status: 'succeeded',
      elapsed_ms: 2,
    });
    stream.push('node.start', { node_id: 'agent', node_type: 'agent', step_id: 's1' });
    await flush();
    expect(nodesOf(bridge)).toEqual({
      start: { status: 'succeeded', elapsedMs: 2, errorCode: null },
      agent: RUNNING,
    });

    // 逐字到达的回答不改节点，画布不用重画
    const before = bridge.view.value;
    stream.push('delta', { node_id: 'agent', text: '七天' });
    await flush();
    expect(bridge.view.value).toBe(before);

    stream.push('run.error', {
      status: 'failed',
      code: 'MODEL_ERROR',
      message: 'boom',
      retryable: true,
      node_id: 'agent',
    });
    await flush();
    expect(nodesOf(bridge).agent).toEqual({
      status: 'failed',
      elapsedMs: null,
      errorCode: 'MODEL_ERROR',
    });
  });

  it('runs from a node on the last run and marks what it reuses', async () => {
    const bridge = await setupWithEndedRun();

    vi.mocked(createDebugRun).mockResolvedValue({ run_id: 'r2', debug_session_id: 's1' });
    vi.mocked(listRunSteps).mockResolvedValue([
      stepOut({ id: 'b0', node_id: 'start', node_type: 'start' }),
      stepOut({ id: 'b1', node_id: 'agent' }),
      stepOut({ id: 'b2', node_id: 'end', node_type: 'end' }),
    ]);
    bridge.runFrom('agent');
    await flush();

    expect(vi.mocked(createDebugRun).mock.calls[1]?.[1]).toEqual({
      draft_revision: 1,
      mode: 'from_node',
      node_id: 'agent',
      base_run_id: 'r1',
    });
    expect(listRunSteps).toHaveBeenCalledWith('r1', expect.any(AbortSignal));
    expect(getRun).toHaveBeenCalledWith('r1', expect.any(AbortSignal));
    await vi.waitFor(() => expect(nodesOf(bridge)).toEqual({ start: reused('r1') }));
    expect(bridge.view.value?.runId).toBe('r2');
    expect(bridge.view.value?.baseRunId).toBe('r1');
    expect(document.querySelector('.task-result__note')?.textContent).toBe('从「智能体」开始');

    lastStream().push('node.start', { node_id: 'agent', node_type: 'agent', step_id: 's9' });
    await flush();
    expect(nodesOf(bridge)).toEqual({ start: reused('r1'), agent: RUNNING });
  });

  it('follows chained runs from a node back to the run that has each step', async () => {
    const steps: Record<string, RunStepOut[]> = {
      r1: [
        stepOut({ id: 'a0', node_id: 'start', node_type: 'start' }),
        stepOut({ id: 'a1', status: 'failed' }),
      ],
      // 沿用的开始节点在 r2 里没有步骤行
      r2: [stepOut({ id: 'b0' }), stepOut({ id: 'b1', node_id: 'end', status: 'failed' })],
    };
    vi.mocked(listRunSteps).mockImplementation((runId) => Promise.resolve(steps[runId] ?? []));
    vi.mocked(getRun).mockImplementation((runId) =>
      Promise.resolve(runOut({ id: runId, base_run_id: runId === 'r2' ? 'r1' : null })),
    );
    const failAt = (nodeId: string) =>
      lastStream().push('run.error', {
        status: 'failed',
        code: 'MODEL_ERROR',
        message: 'boom',
        retryable: true,
        node_id: nodeId,
      });
    const { bridge } = setup();
    await flush();

    // 完整运行在智能体失败；修好后从智能体运行，又在结束节点失败；再从结束节点运行
    await runTask('年假');
    failAt('agent');
    await flush();
    vi.mocked(createDebugRun).mockResolvedValueOnce({ run_id: 'r2', debug_session_id: 's1' });
    bridge.runFrom('agent');
    await flush();
    failAt('end');
    await flush();
    vi.mocked(createDebugRun).mockResolvedValueOnce({ run_id: 'r3', debug_session_id: 's1' });
    bridge.runFrom('end');
    await flush();

    expect(vi.mocked(createDebugRun).mock.calls[2]?.[1]).toMatchObject({ base_run_id: 'r2' });
    // 智能体取 r2 里的结果；它之前的开始节点在 r2 里也是沿用的，顺着基准取最早的 r1
    await vi.waitFor(() =>
      expect(nodesOf(bridge)).toEqual({ agent: reused('r2'), start: reused('r1') }),
    );
    expect(getRun).toHaveBeenCalledWith('r2', expect.any(AbortSignal));
  });

  it('offers a full run when the base run cannot be reused', async () => {
    const bridge = await setupWithEndedRun();

    vi.mocked(createDebugRun).mockRejectedValueOnce(
      problem(400, 'BASE_RUN_INCOMPATIBLE', '节点「智能体」的输出声明变了'),
    );
    bridge.runFrom('agent');
    await flush();
    const box = document.querySelector<HTMLElement>('.el-message-box');
    expect(box?.textContent).toContain(t('errors.BASE_RUN_INCOMPATIBLE'));
    expect(box?.textContent).toContain('节点「智能体」的输出声明变了');

    vi.mocked(createDebugRun).mockResolvedValueOnce({ run_id: 'r3', debug_session_id: 's1' });
    findByText(t('agentRuns.canvas.fullRun'), 'button', box ?? document.body)?.click();
    await vi.waitFor(() => expect(createDebugRun).toHaveBeenCalledTimes(3));
    // 用最近一次完整运行的输入再跑一遍
    expect(vi.mocked(createDebugRun).mock.calls[2]?.[1]).toEqual({
      draft_revision: 1,
      debug_session_id: 's1',
      inputs: { input: '年假' },
      mode: 'full',
    });
    await vi.waitFor(() => expect(bridge.view.value?.runId).toBe('r3'));
  });

  it('shows the error code text when the node cannot be run from', async () => {
    const bridge = await setupWithEndedRun();

    vi.mocked(createDebugRun).mockRejectedValueOnce(problem(400, 'DEBUG_NODE_INVALID'));
    bridge.runFrom('gone');
    await flush();
    expect(messageText()).toBe(t('errors.DEBUG_NODE_INVALID'));
    expect(document.querySelector('.el-message-box')).toBeNull();
  });

  it('does not test the start node', async () => {
    const { bridge } = setup();
    await flush();
    bridge.testNode('start');
    await flush();
    expect(messageText()).toBe(t('errors.DEBUG_NODE_INVALID'));
    expect(getNodeRefs).not.toHaveBeenCalled();
    expect(document.querySelector('.el-dialog')).toBeNull();
  });

  it('clears the canvas on a new session', async () => {
    const { bridge } = setup({ kind: 'chat' });
    await flush();
    const composer = document.querySelector<HTMLTextAreaElement>('textarea[name="query"]');
    typeInto(composer as HTMLTextAreaElement, '你好');
    composer?.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }),
    );
    await flush();
    lastStream().push('node.start', { node_id: 'start', node_type: 'start', step_id: 's0' });
    lastStream().push('run.end', { status: 'succeeded', answer: '你好', elapsed_ms: 1 });
    await flush();
    expect(bridge.view.value?.runId).toBe('r1');

    findByText(t('agentRuns.debug.newSession'))?.click();
    await flush();
    expect(bridge.view.value).toBeNull();
  });

  it('shows a history run on the canvas and goes back to the latest run', async () => {
    vi.mocked(listDebugRuns).mockResolvedValue(pageOf([listItem({ id: 'r0' })]));
    vi.mocked(getRun).mockResolvedValue(runOut({ id: 'r0', kind: 'task' }));
    const bridge = await setupWithEndedRun();

    vi.mocked(listRunSteps).mockResolvedValue([
      stepOut({ id: 'h0', node_id: 'start', node_type: 'start', elapsed_ms: 4 }),
      stepOut({
        id: 'h1',
        node_id: 'agent',
        status: 'failed',
        elapsed_ms: 8,
        error: { code: 'MODEL_ERROR', message: 'boom' },
      }),
    ]);
    findByText(t('agentRuns.debug.history'))?.click();
    await vi.waitFor(() =>
      expect(document.querySelectorAll('.run-history .el-table__row')).toHaveLength(1),
    );
    document.querySelector<HTMLElement>('.run-history .el-table__row')?.click();
    await vi.waitFor(() =>
      expect(nodesOf(bridge)).toEqual({
        start: { status: 'succeeded', elapsedMs: 4, errorCode: null },
        agent: { status: 'failed', elapsedMs: 8, errorCode: 'MODEL_ERROR' },
      }),
    );
    expect(bridge.view.value?.runId).toBe('r0');
    expect(listRunSteps).toHaveBeenCalledWith('r0', expect.any(AbortSignal));

    findByText(t('agentRuns.history.back'))?.click();
    await flush();
    expect(bridge.view.value?.runId).toBe('r1');

    // 再点开，然后直接收起历史：也换回最近一次
    document.querySelector<HTMLElement>('.run-history .el-table__row')?.click();
    await vi.waitFor(() => expect(bridge.view.value?.runId).toBe('r0'));
    findByText(t('agentRuns.debug.history'))?.click();
    await flush();
    expect(bridge.view.value?.runId).toBe('r1');
  });
});
