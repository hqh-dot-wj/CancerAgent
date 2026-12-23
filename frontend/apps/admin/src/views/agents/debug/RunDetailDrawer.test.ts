import '@/workflow/nodes';
import { formatDateTime } from '@agent-platform/shared';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  getRun,
  getRunStep,
  listRunSteps,
  type RunStepDetailOut,
  type RunStepOut,
} from '@/api/agentRuns';
import { i18n } from '@/plugins/i18n';
import { findByText, flush, mount, probeTableColumns, unmountAll } from '@/testing';
import { sampleGraph } from '@/testing/draftEditor';
import type { Graph } from '@/workflow/dsl/types';
import { resetAgentIo } from '@/workflow/nodes/subflow/agentIo';
import RunDetailDrawer from './RunDetailDrawer.vue';
import { problem, runOut, stepOut } from './testing/fixtures';

vi.mock('@/api/agentRuns', async (original) => ({
  ...(await original<typeof import('@/api/agentRuns')>()),
  getRun: vi.fn(),
  listRunSteps: vi.fn(),
  getRunStep: vi.fn(),
}));

const getAgentIo = vi.fn();

vi.mock('@/api/agents', async (original) => ({
  ...(await original<typeof import('@/api/agents')>()),
  getAgentIo: (...args: unknown[]) => getAgentIo(...args),
}));

const t = i18n.global.t;
const STARTED_AT = '2026-12-22T02:00:00Z';
const TIMEOUT = { code: 'NODE_TIMEOUT' as const, message: 'node agent timed out after 60s' };
// 以后的版本才有的节点类型：注册表里没有，没有图标，名字用节点 id（代码节点 M3 起登记了，这里用 skill）
const FUTURE_TYPE = 'skill' as RunStepOut['node_type'];
// 接口按开始时间排：容器里的步骤可能排在容器后面别的步骤之后
const STEPS = [
  stepOut({ id: 'st0', node_id: 'start', node_type: 'start', tokens: { input: 0, output: 0 } }),
  stepOut({ id: 'st1', node_id: 'skill_1', node_type: FUTURE_TYPE, elapsed_ms: null }),
  stepOut({ id: 'st4', node_id: 'answer', node_type: 'answer', status: 'cancelled' }),
  stepOut({ id: 'st2', parent_step_id: 'st1', iteration_index: 0 }),
  stepOut({
    id: 'st3',
    parent_step_id: 'st1',
    iteration_index: 1,
    attempt: 2,
    status: 'failed',
    output_preview: null,
    error: TIMEOUT,
  }),
];

function titledGraph(): Graph {
  const graph = sampleGraph('chat');
  return {
    ...graph,
    nodes: (graph.nodes ?? []).map((node) =>
      node.id === 'agent' ? { ...node, title: '答疑' } : node,
    ),
  };
}

async function openDrawer(runId = 'r1') {
  mount(RunDetailDrawer, { runId, graph: titledGraph(), modelValue: true });
  await flush();
  await vi.waitFor(() =>
    expect(document.querySelector('.run-steps .el-table__row')).not.toBeNull(),
  );
}

function rows(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>('.run-steps .el-table__body .el-table__row')];
}

async function toggle(index: number): Promise<void> {
  rows()[index]?.querySelector<HTMLElement>('.el-table__expand-icon')?.click();
  await flush();
}

/** 展开的那一行的详情 */
function shownDetail(): HTMLElement {
  const detail = document.querySelector<HTMLElement>('.step-detail');
  if (!detail) {
    throw new Error('没有展开的步骤');
  }
  return detail;
}

function textsOf(root: ParentNode, selector: string): string[] {
  return [...root.querySelectorAll(selector)].map((node) =>
    node.textContent.replace(/\s+/g, ' ').trim(),
  );
}

function nodeCells(): string[] {
  return rows().map((row) => textsOf(row, '.run-steps__name, .run-steps__extra').join(' '));
}

describe('run detail drawer', () => {
  beforeEach(() => {
    vi.mocked(getRun).mockResolvedValue(
      runOut({ status: 'failed', error: { ...TIMEOUT, node_id: 'agent' }, started_at: STARTED_AT }),
    );
    vi.mocked(listRunSteps).mockResolvedValue(STEPS);
  });

  afterEach(() => {
    unmountAll();
    resetAgentIo();
    vi.clearAllMocks();
  });

  it('heads with the start time, status, readouts and the error of the run', async () => {
    await openDrawer();
    expect(getRun).toHaveBeenCalledWith('r1', expect.any(AbortSignal));
    expect(listRunSteps).toHaveBeenCalledWith('r1', expect.any(AbortSignal));

    const header = document.querySelector('.el-drawer__header')?.textContent ?? '';
    expect(header).toContain(formatDateTime(STARTED_AT));
    expect(header).toContain(t('agentRuns.status.failed'));
    const readouts = document.querySelector('.run-detail .run-readouts')?.textContent ?? '';
    expect(readouts).toContain('耗时 3.2 秒');
    expect(readouts).toContain('输入 1,024 tokens');
    expect(readouts).toContain('花费 0.012 元');
    expect(document.querySelector('.run-detail__error')?.textContent).toBe(
      t('agentRuns.errorCodes.NODE_TIMEOUT'),
    );
  });

  it('names each step after its node and nests the steps of a container', async () => {
    await openDrawer();
    expect(nodeCells()).toEqual([
      '开始',
      'skill_1',
      '答疑 第 1 轮',
      '答疑 第 2 轮 第 2 次',
      '回复',
    ]);
    // 容器里的步骤缩进；注册表里没有的类型没有图标
    expect(rows()[2]?.querySelector<HTMLElement>('.run-steps__node')?.style.paddingLeft).toBe(
      '20px',
    );
    expect(rows()[0]?.querySelector('.run-steps__icon svg')).not.toBeNull();
    expect(rows()[1]?.querySelector('.run-steps__icon')).toBeNull();

    const cells = (index: number) =>
      [...(rows()[index]?.querySelectorAll('td') ?? [])].map((cell) => cell.textContent.trim());
    // 开始时间按浏览器时区显示时分秒
    const clock = new Date(STARTED_AT).toTimeString().slice(0, 8);
    expect(cells(0).slice(2)).toEqual([t('agentRuns.status.succeeded'), '1.2 秒', '—', clock]);
    expect(cells(1)[3]).toBe('—');
    expect(cells(2)[4]).toBe('1,024 / 256');
    expect(cells(3)[2]).toBe(t('agentRuns.status.failed'));
    expect(cells(4)[2]).toBe(t('agentRuns.status.cancelled'));
  });

  it('shows a call still waiting for confirmation as not run once the run has ended', async () => {
    const paused = stepOut({ id: 'st9', status: 'paused', ended_at: null, elapsed_ms: null });
    vi.mocked(getRun).mockResolvedValue(runOut({ status: 'cancelled', started_at: STARTED_AT }));
    vi.mocked(listRunSteps).mockResolvedValue([paused]);
    const waiting = {
      call_id: 'c1',
      function_name: 'crm__create_ticket',
      binding_id: 'bind_1',
      operation: 'create_ticket',
      arguments: { title: '退货' },
      status: 'pending',
      elapsed_ms: null,
      result_preview: null,
      error: null,
    };
    vi.mocked(getRunStep).mockResolvedValue({
      ...paused,
      input: null,
      output: null,
      input_truncated: false,
      output_truncated: false,
      detail: { tool_calls: [waiting] },
    } as RunStepDetailOut);
    await openDrawer();

    await toggle(0);
    await vi.waitFor(() =>
      expect(shownDetail().textContent).toContain(t('agentRuns.toolCalls.status.skipped')),
    );
    expect(shownDetail().textContent).not.toContain(t('agentRuns.toolCalls.status.pending'));
  });

  it('expands a step into its previews and error, and loads the full content', async () => {
    const full: RunStepDetailOut = {
      ...stepOut(),
      input: { query: '退货怎么办理？', history: ['你好'] },
      output: { text: '七天内可以退货，详见售后制度第三章' },
      input_truncated: false,
      output_truncated: true,
    };
    vi.mocked(getRunStep).mockResolvedValue(full);
    await openDrawer();

    await toggle(3);
    expect(textsOf(shownDetail(), '.step-detail__error')).toEqual([
      `${t('agentRuns.errorCodes.NODE_TIMEOUT')}：${TIMEOUT.message}`,
    ]);
    expect(textsOf(shownDetail(), '.step-detail__pre')).toHaveLength(1);
    await toggle(3);

    await toggle(2);
    const detail = shownDetail();
    expect(detail.querySelector('.step-detail__pre')?.textContent).toBe(
      JSON.stringify({ query: '退货怎么办理？' }, null, 2),
    );

    findByText(t('agentRuns.steps.full'))?.click();
    await flush();
    expect(getRunStep).toHaveBeenCalledWith('r1', 'st2', expect.any(AbortSignal));
    await vi.waitFor(() =>
      expect(detail.querySelector('.step-detail__pre')?.textContent).toBe(
        JSON.stringify(full.input, null, 2),
      ),
    );
    expect(textsOf(detail, '.step-detail__label')).toEqual([
      t('agentRuns.steps.input'),
      `${t('agentRuns.steps.output')} ${t('agentRuns.steps.truncated')}`,
    ]);
    expect(findByText(t('agentRuns.steps.full'))).toBeUndefined();
  });

  it('opens a child run on top, titled with its agent; its steps stay in it', async () => {
    const CHILD_AT = '2026-12-22T02:00:01Z';
    const subflow = stepOut({ id: 'st5', node_id: 'sub_1', node_type: 'subflow' });
    const childStep = stepOut({ id: 'cs1', node_id: 'llm_9', node_type: 'llm' });
    vi.mocked(getRun).mockImplementation((id) =>
      Promise.resolve(
        id === 'r-child'
          ? runOut({ id, agent_id: 'a-sum', kind: 'task', started_at: CHILD_AT })
          : runOut({ started_at: STARTED_AT }),
      ),
    );
    vi.mocked(listRunSteps).mockImplementation((id) =>
      Promise.resolve(id === 'r-child' ? [childStep] : [subflow]),
    );
    vi.mocked(getRunStep).mockResolvedValue({
      ...subflow,
      input: null,
      output: null,
      input_truncated: false,
      output_truncated: false,
      detail: { child_run_id: 'r-child' },
    } as RunStepDetailOut);
    getAgentIo.mockResolvedValue({ agent_id: 'a-sum', name: '摘要', kind: 'task' });
    await openDrawer();
    expect(nodeCells()).toEqual(['子流程']);

    await toggle(0);
    await vi.waitFor(() => expect(findByText(t('agentRuns.steps.childRun'))).toBeDefined());
    findByText(t('agentRuns.steps.childRun'))?.click();
    await vi.waitFor(() => expect(document.querySelectorAll('.el-drawer')).toHaveLength(2));
    expect(getRun).toHaveBeenCalledWith('r-child', expect.any(AbortSignal));
    expect(listRunSteps).toHaveBeenCalledWith('r-child', expect.any(AbortSignal));
    const child = [...document.querySelectorAll<HTMLElement>('.el-drawer')].at(-1);
    await vi.waitFor(() =>
      expect(child?.querySelector('.run-detail__title')?.textContent?.trim()).toBe('摘要'),
    );
    expect(child?.querySelector('.run-detail__time')?.textContent).toBe(formatDateTime(CHILD_AT));
    expect(getAgentIo).toHaveBeenCalledWith('a-sum');
    // 子运行的步骤在子运行的抽屉里，节点名按类型写；父运行的步骤表不变
    await vi.waitFor(() =>
      expect(textsOf(child!, '.run-steps .el-table__row .run-steps__name')).toEqual(['大模型']),
    );
    const parent = document.querySelectorAll<HTMLElement>('.el-drawer')[0]!;
    expect(textsOf(parent, '.run-steps .el-table__body .run-steps__name')).toEqual(['子流程']);
    // 父运行的标题照旧是开始时间
    expect(parent.querySelector('.run-detail__title')?.textContent?.trim()).toBe(
      formatDateTime(STARTED_AT),
    );
  });

  it('renders every column without throwing on partial rows', async () => {
    await openDrawer();
    const probe = probeTableColumns();
    expect(probe.failures).toEqual([]);
    expect(probe.probed).toBe(6);
  });

  it('says why when the run cannot be loaded', async () => {
    vi.mocked(getRun).mockRejectedValue(problem(404, 'RUN_NOT_FOUND'));
    mount(RunDetailDrawer, { runId: 'gone', graph: null, modelValue: true });
    await vi.waitFor(() =>
      expect(document.querySelector('.el-message')?.textContent).toContain(
        t('errors.RUN_NOT_FOUND'),
      ),
    );
    expect(document.body.textContent).toContain(t('agentRuns.steps.empty'));
  });
});
