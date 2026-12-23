import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { listRunSteps } from '@/api/agentRuns';
import { i18n } from '@/plugins/i18n';
import { flush, mount, unmountAll } from '@/testing';
import { type CanvasNodeRun, createRunBridge, type RunBridge } from '@/workflow/canvas/runBridge';
import NodeRunTab from './NodeRunTab.vue';
import { stepOut } from './testing/fixtures';
import { withRunBridge } from './testing/runBridgeHost';

vi.mock('@/api/agentRuns', async (original) => ({
  ...(await original<typeof import('@/api/agentRuns')>()),
  listRunSteps: vi.fn(),
  // 智能体、工具步骤一展开就取一次详情（工具调用只在 detail 里），这里不发真实请求
  getRunStep: vi.fn().mockReturnValue(new Promise(() => {})),
}));

const t = i18n.global.t;
const SYNC_MS = 1000;
const SYNC_TRIES = 5;
const SUCCEEDED: CanvasNodeRun = { status: 'succeeded', elapsedMs: 1200, errorCode: null };

function setup(): RunBridge {
  const bridge = createRunBridge();
  mount(withRunBridge(NodeRunTab, bridge), { nodeId: 'agent' });
  return bridge;
}

function show(bridge: RunBridge, node: CanvasNodeRun, baseRunId: string | null = null): void {
  bridge.setView({ runId: 'r1', baseRunId, nodes: new Map([['agent', node]]) });
}

function steps(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>('.node-run-tab__step')];
}

function tagsOf(step: HTMLElement | undefined): string[] {
  return [...(step?.querySelectorAll('.node-run-tab__head .el-tag') ?? [])].map((node) =>
    node.textContent.trim(),
  );
}

describe('node run tab', () => {
  beforeEach(() => {
    vi.mocked(listRunSteps).mockResolvedValue([
      stepOut({ id: 's0', node_id: 'start', node_type: 'start' }),
      stepOut({
        id: 's1',
        status: 'failed',
        error: { code: 'MODEL_ERROR', message: 'rate limited' },
        tokens: { input: 0, output: 0 },
      }),
      stepOut({ id: 's2', attempt: 2 }),
      stepOut({ id: 's3', node_id: 'end', node_type: 'end' }),
    ]);
  });

  afterEach(() => {
    unmountAll();
    vi.useRealTimers();
    vi.clearAllMocks();
  });

  it('says so when the canvas shows no run of this node', async () => {
    const bridge = setup();
    await flush();
    expect(document.body.textContent).toContain(t('agentRuns.steps.empty'));

    // 单节点试跑别的节点：这个节点没有状态
    bridge.setView({ runId: 'r1', baseRunId: null, nodes: new Map() });
    await flush();
    expect(listRunSteps).not.toHaveBeenCalled();
    expect(document.body.textContent).toContain(t('agentRuns.steps.empty'));
  });

  it('lists the steps of this node in the run on the canvas', async () => {
    const bridge = setup();
    show(bridge, SUCCEEDED);
    await vi.waitFor(() => expect(steps()).toHaveLength(2));

    expect(listRunSteps).toHaveBeenCalledWith('r1', expect.any(AbortSignal));
    const [first, second] = steps();
    expect(tagsOf(first)).toEqual([t('agentRuns.status.failed')]);
    expect(first?.textContent).toContain('模型返回了错误：rate limited');
    // 没有 token 的不写读数
    expect(first?.textContent).not.toContain('tokens');
    expect(tagsOf(second)).toEqual([t('agentRuns.status.succeeded')]);
    expect(second?.textContent).toContain('第 2 次');
    expect(second?.querySelector('.run-readouts')?.textContent).toBe(
      '耗时 1.2 秒输入 1,024 tokens输出 256 tokens',
    );
    expect(second?.textContent).toContain('退货怎么办理？');
    expect(second?.textContent).toContain('七天内可以退货');
  });

  it('shows the tool calls from the stream while the node is still running', async () => {
    vi.mocked(listRunSteps).mockResolvedValue([
      stepOut({ id: 's1', status: 'running', ended_at: null, elapsed_ms: null }),
    ]);
    const bridge = setup();
    const call = {
      callId: 'c1',
      bindingId: 'bind_1',
      operation: 'search_orders',
      agentId: null,
      childRunId: null,
      skill: null,
      argumentsPreview: { keyword: '台灯' },
      status: 'running' as const,
      elapsedMs: null,
      resultPreview: null,
    };
    show(bridge, { status: 'running', elapsedMs: null, errorCode: null, toolCalls: [call] });
    await vi.waitFor(() => expect(steps()).toHaveLength(1));
    await vi.waitFor(() => expect(steps()[0]?.textContent).toContain('search_orders'));
  });

  it('takes a reused node from the base run when the view does not say where', async () => {
    const bridge = setup();
    show(bridge, { status: 'reused', elapsedMs: null, errorCode: null }, 'r0');
    await vi.waitFor(() => expect(steps()).toHaveLength(2));

    expect(listRunSteps).toHaveBeenCalledWith('r0', expect.any(AbortSignal));
    expect(tagsOf(steps()[1])).toEqual([
      t('agentRuns.status.succeeded'),
      t('agentRuns.status.reused'),
    ]);
  });

  it('takes a reused node from the run that has its step along a chain', async () => {
    const bridge = setup();
    // 连着从这里往下跑：r3 的基准是 r2，这个节点在 r2 里也是沿用的，步骤在更早的 r1 里
    const node: CanvasNodeRun = {
      status: 'reused',
      elapsedMs: null,
      errorCode: null,
      sourceRunId: 'r1',
    };
    bridge.setView({ runId: 'r3', baseRunId: 'r2', nodes: new Map([['agent', node]]) });
    await vi.waitFor(() => expect(steps()).toHaveLength(2));

    expect(listRunSteps).toHaveBeenCalledTimes(1);
    expect(listRunSteps).toHaveBeenCalledWith('r1', expect.any(AbortSignal));
    expect(tagsOf(steps()[1])).toEqual([
      t('agentRuns.status.succeeded'),
      t('agentRuns.status.reused'),
    ]);
  });

  it('fetches again when the node ends while the run streams', async () => {
    const bridge = setup();
    show(bridge, { status: 'running', elapsedMs: null, errorCode: null });
    await vi.waitFor(() => expect(listRunSteps).toHaveBeenCalledTimes(1));

    show(bridge, SUCCEEDED);
    await vi.waitFor(() => expect(listRunSteps).toHaveBeenCalledTimes(2));
  });

  it('polls a few times until the written steps catch up with the canvas', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    // 步骤批量写入：节点刚结束时接口里还是运行中
    vi.mocked(listRunSteps).mockResolvedValue([stepOut({ status: 'running', ended_at: null })]);
    const bridge = setup();
    show(bridge, SUCCEEDED);
    await vi.waitFor(() => expect(listRunSteps).toHaveBeenCalledTimes(1));
    await flush();

    vi.mocked(listRunSteps).mockResolvedValue([stepOut()]);
    vi.advanceTimersByTime(SYNC_MS);
    await vi.waitFor(() => expect(listRunSteps).toHaveBeenCalledTimes(2));
    await flush();
    expect(tagsOf(steps()[0])).toEqual([t('agentRuns.status.succeeded')]);

    // 对上了就不再拉
    vi.advanceTimersByTime(SYNC_MS * SYNC_TRIES);
    await flush();
    expect(listRunSteps).toHaveBeenCalledTimes(2);
  });

  it('gives up after a few tries', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    vi.mocked(listRunSteps).mockResolvedValue([stepOut({ status: 'running', ended_at: null })]);
    const bridge = setup();
    show(bridge, SUCCEEDED);
    await vi.waitFor(() => expect(listRunSteps).toHaveBeenCalledTimes(1));

    for (let tick = 0; tick < SYNC_TRIES + 2; tick += 1) {
      await flush();
      vi.advanceTimersByTime(SYNC_MS);
    }
    await flush();
    expect(listRunSteps).toHaveBeenCalledTimes(1 + SYNC_TRIES);
  });
});
