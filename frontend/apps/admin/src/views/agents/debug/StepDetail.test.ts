import type { ToolCallState } from '@agent-platform/chat-ui';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { getRunStep, type RunStepDetailOut, type RunStepOut } from '@/api/agentRuns';
import { i18n } from '@/plugins/i18n';
import { findByText, flush, mount, unmountAll } from '@/testing';
import StepDetail from './StepDetail.vue';
import { problem, stepOut } from './testing/fixtures';

vi.mock('@/api/agentRuns', async (original) => ({
  ...(await original<typeof import('@/api/agentRuns')>()),
  getRunStep: vi.fn(),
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
    expect(document.querySelector('.step-detail__pre')?.textContent).toBe(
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
    expect(document.querySelectorAll('.step-detail__pre').length).toBeGreaterThan(0);
  });
});
