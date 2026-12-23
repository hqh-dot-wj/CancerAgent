import { afterEach, describe, expect, it, vi } from 'vitest';
import { getRunStep, type RunStepDetailOut, type RunStepOut } from '@/api/agentRuns';
import { i18n } from '@/plugins/i18n';
import { mount, unmountAll } from '@/testing';
import StepDetail from './StepDetail.vue';
import { stepOut } from './testing/fixtures';
import { codeRunOf } from './toolCalls';

vi.mock('@/api/agentRuns', async (original) => ({
  ...(await original<typeof import('@/api/agentRuns')>()),
  getRunStep: vi.fn(),
}));

const t = i18n.global.t;

const TRACEBACK = [
  'Traceback (most recent call last):',
  '  File "main.py", line 2, in main',
  'ZeroDivisionError: division by zero',
].join('\n');

function codeStep(overrides: Partial<RunStepOut> = {}): RunStepOut {
  return stepOut({
    node_id: 'code_1',
    node_type: 'code',
    tokens: { input: 0, output: 0 },
    input_preview: { arg1: '你好' },
    output_preview: { result: '你好' },
    ...overrides,
  });
}

function detailOf(step: RunStepOut, code: unknown): RunStepDetailOut {
  return {
    ...step,
    input: step.input_preview,
    output: step.output_preview,
    input_truncated: false,
    output_truncated: false,
    detail: { code },
  };
}

/** 每一块：标题（不含标签）、标签、内容 */
function blocks(): { label: string; tags: string[]; text: string }[] {
  return [...document.querySelectorAll('.step-detail__block')].map((block) => ({
    label: block.querySelector('dt')?.firstChild?.textContent?.trim() ?? '',
    tags: [...block.querySelectorAll('dt .el-tag')].map((tag) => tag.textContent?.trim() ?? ''),
    text: block.querySelector('dd')?.textContent ?? '',
  }));
}

describe('step detail of a code node', () => {
  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('shows stdout and stderr as two blocks and marks the truncated one', async () => {
    const step = codeStep();
    vi.mocked(getRunStep).mockResolvedValue(
      detailOf(step, {
        stdout: 'step 1\nstep 2\n',
        stderr: 'DeprecationWarning: old api',
        stdout_truncated: false,
        stderr_truncated: true,
        traceback: '',
        elapsed_ms: 12,
      }),
    );
    mount(StepDetail, { runId: 'r1', step });

    // 标准输出只在步骤详情里：展开就取，不用点「完整内容」
    expect(getRunStep).toHaveBeenCalledWith('r1', 'st1', expect.any(AbortSignal));
    await vi.waitFor(() => expect(blocks()).toHaveLength(4));
    expect(blocks().slice(2)).toEqual([
      { label: t('agentRuns.steps.stdout'), tags: [], text: 'step 1\nstep 2\n' },
      {
        label: t('agentRuns.steps.stderr'),
        tags: [t('agentRuns.steps.truncated')],
        text: 'DeprecationWarning: old api',
      },
    ]);
    expect(document.querySelectorAll('.step-detail pre')).toHaveLength(4);
  });

  it('leaves out empty output and shows the traceback under the error', async () => {
    const error = { code: 'CODE_FAILED' as const, message: 'ZeroDivisionError: division by zero' };
    const step = codeStep({ status: 'failed', output_preview: null, error });
    vi.mocked(getRunStep).mockResolvedValue(
      detailOf(step, { stdout: '', stderr: '', traceback: TRACEBACK, elapsed_ms: 8 }),
    );
    mount(StepDetail, { runId: 'r1', step });

    await vi.waitFor(() => expect(blocks().at(-1)?.label).toBe(t('agentRuns.steps.traceback')));
    expect(blocks().map((block) => block.label)).toEqual([
      t('agentRuns.steps.input'),
      t('agentRuns.steps.error'),
      t('agentRuns.steps.traceback'),
    ]);
    expect(blocks()[1]?.text).toBe(
      t('agentRuns.steps.errorWithMessage', {
        text: t('agentRuns.errorCodes.CODE_FAILED'),
        message: error.message,
      }),
    );
    expect(blocks()[2]?.text).toBe(TRACEBACK);
  });

  it('reads detail.code field by field and drops what does not fit', () => {
    expect(codeRunOf(null)).toBeNull();
    expect(codeRunOf({ code: 'not an object' })).toBeNull();
    expect(codeRunOf({ code: { stdout: 3, stderr: 'e', stderr_truncated: 'yes' } })).toEqual({
      stdout: '',
      stderr: 'e',
      stdoutTruncated: false,
      stderrTruncated: false,
      traceback: '',
    });
  });
});
