import type { ToolCallState } from '@agent-platform/chat-ui';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  getRun,
  getRunStep,
  listRunSteps,
  type RunStepDetailOut,
  type RunStepOut,
} from '@/api/agentRuns';
import { i18n } from '@/plugins/i18n';
import { findByText, flush, mount, unmountAll } from '@/testing';
import { resetAgentIo } from '@/workflow/nodes/subflow/agentIo';
import StepDetail from './StepDetail.vue';
import { problem, runOut, stepOut } from './testing/fixtures';

vi.mock('@/api/agentRuns', async (original) => ({
  ...(await original<typeof import('@/api/agentRuns')>()),
  getRunStep: vi.fn(),
  getRun: vi.fn(),
  listRunSteps: vi.fn(),
}));

const getAgentIo = vi.fn();

vi.mock('@/api/agents', async (original) => ({
  ...(await original<typeof import('@/api/agents')>()),
  getAgentIo: (...args: unknown[]) => getAgentIo(...args),
}));

const t = i18n.global.t;

function detailOf(step: RunStepOut, detail: Record<string, unknown>): RunStepDetailOut {
  return {
    ...step,
    input: step.input_preview,
    output: step.output_preview,
    input_truncated: false,
    output_truncated: false,
    detail,
  };
}

function items(): { name: string; status: string; elapsed: string; blocks: string[] }[] {
  return [...document.querySelectorAll('.tool-call-list__item')].map((item) => ({
    name: item.querySelector('.tool-call-list__name')?.textContent?.trim() ?? '',
    status: item.querySelector('.el-tag')?.textContent?.trim() ?? '',
    elapsed: item.querySelector('.tool-call-list__elapsed')?.textContent?.trim() ?? '',
    blocks: [...item.querySelectorAll('dd')].map((node) => node.textContent?.trim() ?? ''),
  }));
}

describe('step detail with tool calls', () => {
  afterEach(() => {
    unmountAll();
    resetAgentIo();
    vi.clearAllMocks();
  });

  it('lists the tool calls of an agent step from its detail', async () => {
    const step = stepOut({ status: 'failed' });
    vi.mocked(getRunStep).mockResolvedValue(
      detailOf(step, {
        steps: [],
        tool_calls: [
          {
            call_id: 'call_1',
            function_name: 'search_orders',
            binding_id: 'b1',
            operation: 'search',
            arguments: { q: '年假' },
            status: 'succeeded',
            elapsed_ms: 320,
            result_preview: { rows: 2 },
            error: null,
          },
          {
            call_id: 'call_2',
            function_name: 'create_order',
            binding_id: 'b1',
            operation: 'create',
            arguments: { sku: 'A-1' },
            status: 'rejected',
            elapsed_ms: 0,
            result_preview: null,
            error: { code: 'TOOL_REJECTED', message: '用户拒绝' },
          },
          { call_id: 'call_3', function_name: 'notify', status: 'pending' },
          'not a call',
        ],
      }),
    );
    mount(StepDetail, { runId: 'r1', step });

    // 工具调用只在步骤详情里：展开就取，不用点「完整内容」
    expect(getRunStep).toHaveBeenCalledWith('r1', 'st1', expect.any(AbortSignal));
    await vi.waitFor(() => expect(items()).toHaveLength(3));
    expect(items()).toEqual([
      {
        name: 'search_orders',
        status: t('agentRuns.toolCalls.status.succeeded'),
        elapsed: '320 ms',
        blocks: [JSON.stringify({ q: '年假' }, null, 2), JSON.stringify({ rows: 2 }, null, 2)],
      },
      {
        // 确认被拒：没有执行过，耗时不写
        name: 'create_order',
        status: t('agentRuns.toolCalls.status.rejected'),
        elapsed: '',
        blocks: [
          JSON.stringify({ sku: 'A-1' }, null, 2),
          t('agentRuns.steps.errorWithMessage', {
            text: t('agentRuns.errorCodes.TOOL_REJECTED'),
            message: '用户拒绝',
          }),
        ],
      },
      // 步骤已经失败：还在等确认的不会再执行
      { name: 'notify', status: t('agentRuns.toolCalls.status.skipped'), elapsed: '', blocks: [] },
    ]);
    expect(document.querySelectorAll('.tool-call-list .el-tag')[2]?.className).toContain(
      'el-tag--info',
    );
    // 函数名和操作名不同时，操作名跟在后面
    expect(document.querySelector('.tool-call-list__operation')?.textContent?.trim()).toBe(
      'search',
    );
    // 输入、输出还是预览，「完整内容」照旧
    expect(document.querySelector('.detail-block__pre')?.textContent).toBe(
      JSON.stringify(step.input_preview, null, 2),
    );
    expect(findByText(t('agentRuns.steps.full'))).toBeDefined();
  });

  it('keeps a call awaiting confirmation pending only while the step and the run wait', async () => {
    const step = stepOut({ node_id: 'mail', node_type: 'tool', status: 'paused' });
    vi.mocked(getRunStep).mockResolvedValue(
      detailOf(step, {
        tool_call: { call_id: 'node', function_name: null, operation: 'send', status: 'pending' },
      }),
    );
    const view = mount(StepDetail, { runId: 'r1', step, runEnded: false });
    await vi.waitFor(() =>
      expect(items()[0]?.status).toBe(t('agentRuns.toolCalls.status.pending')),
    );

    view.props.runEnded = true;
    await vi.waitFor(() =>
      expect(items()[0]?.status).toBe(t('agentRuns.toolCalls.status.skipped')),
    );
  });

  it('shows the one call of a tool step under its operation name', async () => {
    const step = stepOut({ node_id: 'mail', node_type: 'tool', status: 'failed' });
    vi.mocked(getRunStep).mockResolvedValue(
      detailOf(step, {
        tool_call: {
          call_id: 'node',
          function_name: null,
          binding_id: 'b2',
          operation: 'send_mail',
          arguments: { to: 'a@example.com' },
          status: 'failed',
          elapsed_ms: 1200,
          result_preview: null,
          error: { code: 'TOOL_FAILED', message: 'SMTP 535' },
        },
      }),
    );
    mount(StepDetail, { runId: 'r1', step });

    await vi.waitFor(() => expect(items()).toHaveLength(1));
    expect(items()[0]).toMatchObject({
      name: 'send_mail',
      status: t('agentRuns.toolCalls.status.failed'),
      elapsed: '1.2 秒',
    });
    expect(document.querySelector('.tool-call-list__operation')).toBeNull();
  });

  it('shows the request of an HTTP step', async () => {
    const step = stepOut({ node_id: 'fetch', node_type: 'http_request' });
    vi.mocked(getRunStep).mockResolvedValue(
      detailOf(step, {
        http: {
          method: 'POST',
          url: 'https://api.example.com/v1/…/orders',
          status_code: 502,
          elapsed_ms: 830,
        },
      }),
    );
    mount(StepDetail, { runId: 'r1', step });

    await vi.waitFor(() => expect(document.querySelector('.step-detail__http')).not.toBeNull());
    const http = document.querySelector('.step-detail__http');
    expect(http?.querySelector('code')?.textContent).toBe(
      'POST https://api.example.com/v1/…/orders',
    );
    expect(http?.querySelector('.el-tag')?.textContent?.trim()).toBe('502');
    expect(http?.querySelector('.el-tag')?.className).toContain('el-tag--danger');
    expect(http?.textContent).toContain('830 ms');
    expect(document.querySelector('.tool-call-list')).toBeNull();
  });

  it('uses the calls merged from the stream while the node runs, then the detail', async () => {
    const live: ToolCallState[] = [
      {
        callId: 'c1',
        bindingId: 'b1',
        operation: 'search',
        agentId: null,
        childRunId: null,
        skill: null,
        argumentsPreview: { q: '年假' },
        status: 'running',
        elapsedMs: null,
        resultPreview: null,
      },
    ];
    const view = mount(StepDetail, {
      runId: 'r1',
      step: stepOut({ status: 'running', output_preview: null }),
      liveToolCalls: live as ToolCallState[] | null,
    });
    await flush();

    expect(getRunStep).not.toHaveBeenCalled();
    expect(items()).toEqual([
      {
        name: 'search',
        status: t('agentRuns.toolCalls.status.running'),
        elapsed: '',
        blocks: [JSON.stringify({ q: '年假' }, null, 2)],
      },
    ]);

    const done = stepOut();
    vi.mocked(getRunStep).mockResolvedValue(
      detailOf(done, {
        tool_calls: [
          { call_id: 'c1', function_name: 'search', status: 'succeeded', elapsed_ms: 40 },
        ],
      }),
    );
    view.props.step = done;
    view.props.liveToolCalls = null;
    await vi.waitFor(() =>
      expect(items()[0]?.status).toBe(t('agentRuns.toolCalls.status.succeeded')),
    );
    expect(getRunStep).toHaveBeenCalledTimes(1);
  });

  it('fetches nothing for other nodes and stays quiet when the detail fails', async () => {
    mount(StepDetail, { runId: 'r1', step: stepOut({ node_id: 'llm', node_type: 'llm' }) });
    await flush();
    expect(getRunStep).not.toHaveBeenCalled();

    vi.mocked(getRunStep).mockRejectedValue(problem(404, 'RUN_STEP_NOT_FOUND'));
    mount(StepDetail, { runId: 'r1', step: stepOut() });
    await vi.waitFor(() => expect(getRunStep).toHaveBeenCalledTimes(1));
    await flush();
    expect(document.querySelector('.el-message')).toBeNull();
    expect(document.querySelectorAll('.detail-block__pre').length).toBeGreaterThan(0);
  });

  it('names an agent tool after its target and opens its child run', async () => {
    const step = stepOut();
    vi.mocked(getRun).mockResolvedValue(runOut({ id: 'r-child', agent_id: 'a-sum' }));
    vi.mocked(listRunSteps).mockResolvedValue([]);
    vi.mocked(getRunStep).mockResolvedValue(
      detailOf(step, {
        tool_calls: [
          {
            call_id: 'call_1',
            function_name: 'summarize',
            binding_id: null,
            operation: null,
            agent_id: 'a-sum',
            arguments: { doc: '长文' },
            status: 'succeeded',
            elapsed_ms: 2100,
            result_preview: { summary: '三句话' },
            error: null,
            child_run_id: 'r-child',
          },
          {
            call_id: 'call_2',
            function_name: 'faq',
            binding_id: null,
            operation: null,
            agent_id: 'a-gone',
            status: 'failed',
            error: { code: 'SUBFLOW_FAILED', message: '' },
          },
        ],
      }),
    );
    getAgentIo.mockImplementation((id: string) =>
      id === 'a-sum'
        ? Promise.resolve({ agent_id: id, name: '摘要', kind: 'task' })
        : Promise.reject(problem(404, 'AGENT_NOT_FOUND')),
    );
    mount(StepDetail, { runId: 'r1', step });

    await vi.waitFor(() => expect(items()[0]?.name).toBe('摘要'));
    // 取不到目标的名字时写函数名
    expect(items()[1]?.name).toBe('faq');
    const codes = [...document.querySelectorAll('.tool-call-list__operation')].map((item) =>
      item.textContent?.trim(),
    );
    expect(codes).toEqual(['summarize']);

    const link = findByText(t('agentRuns.steps.childRun'), 'button');
    expect(document.querySelectorAll('.tool-call-list .child-run-link')).toHaveLength(1);
    link?.click();
    await vi.waitFor(() => expect(getRun).toHaveBeenCalledWith('r-child', expect.any(AbortSignal)));
    expect(listRunSteps).toHaveBeenCalledWith('r-child', expect.any(AbortSignal));
  });

  it('uses the agent and child run of live agent-tool calls', async () => {
    getAgentIo.mockResolvedValue({ agent_id: 'a-sum', name: '摘要', kind: 'task' });
    const live: ToolCallState[] = [
      {
        callId: 'c1',
        bindingId: null,
        operation: null,
        agentId: 'a-sum',
        childRunId: 'r-child',
        skill: null,
        argumentsPreview: null,
        status: 'succeeded',
        elapsedMs: 40,
        resultPreview: null,
      },
    ];
    mount(StepDetail, {
      runId: 'r1',
      step: stepOut({ status: 'running' }),
      liveToolCalls: live as ToolCallState[] | null,
    });
    await vi.waitFor(() => expect(items()[0]?.name).toBe('摘要'));
    expect(findByText(t('agentRuns.steps.childRun'), 'button')).toBeDefined();
  });

  it('opens the child run of a subflow step', async () => {
    const step = stepOut({ node_id: 'sub_1', node_type: 'subflow' });
    vi.mocked(getRunStep).mockResolvedValue(detailOf(step, { child_run_id: 'r-child' }));
    vi.mocked(getRun).mockResolvedValue(runOut({ id: 'r-child', agent_id: 'a-sum' }));
    vi.mocked(listRunSteps).mockResolvedValue([]);
    getAgentIo.mockResolvedValue({ agent_id: 'a-sum', name: '摘要', kind: 'task' });
    mount(StepDetail, { runId: 'r1', step });

    expect(getRunStep).toHaveBeenCalledWith('r1', 'st1', expect.any(AbortSignal));
    await vi.waitFor(() =>
      expect(findByText(t('agentRuns.steps.childRun'), 'button')).toBeDefined(),
    );
    findByText(t('agentRuns.steps.childRun'), 'button')?.click();
    await vi.waitFor(() => expect(getRun).toHaveBeenCalledWith('r-child', expect.any(AbortSignal)));
  });

  it('says how a failed step was handled by its error policy', async () => {
    const error = { code: 'NODE_TIMEOUT' as const, message: '' };
    const failed = stepOut({ node_id: 'llm', node_type: 'llm', status: 'failed', error });
    vi.mocked(getRunStep).mockResolvedValue(detailOf(failed, { error_handling: 'default' }));
    mount(StepDetail, { runId: 'r1', step: failed });

    expect(getRunStep).toHaveBeenCalledTimes(1);
    await vi.waitFor(() =>
      expect(document.querySelector('.step-detail .el-tag')?.textContent?.trim()).toBe(
        t('agentRuns.steps.errorHandling.default'),
      ),
    );
    expect(document.querySelector('.step-detail__error')?.textContent).toBe(
      t('agentRuns.errorCodes.NODE_TIMEOUT'),
    );
    unmountAll();

    vi.mocked(getRunStep).mockResolvedValue(detailOf(failed, { error_handling: 'fail_branch' }));
    mount(StepDetail, { runId: 'r1', step: failed });
    await vi.waitFor(() =>
      expect(document.querySelector('.step-detail .el-tag')?.textContent?.trim()).toBe(
        t('agentRuns.steps.errorHandling.fail_branch'),
      ),
    );
    unmountAll();

    // 终止运行：没有 error_handling，只有错误
    vi.mocked(getRunStep).mockResolvedValue(detailOf(failed, {}));
    mount(StepDetail, { runId: 'r1', step: failed });
    expect(getRunStep).toHaveBeenCalledTimes(3);
    await flush();
    expect(document.querySelector('.step-detail__error')).not.toBeNull();
    expect(document.querySelector('.step-detail .el-tag')).toBeNull();
  });
});
