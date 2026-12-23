import { afterEach, beforeEach, describe, expect, it, type MockInstance, vi } from 'vitest';
import {
  getRun,
  getRunFile,
  getRunStep,
  listRunSteps,
  type RunFileLinkOut,
  type RunStepDetailOut,
  type RunStepOut,
} from '@/api/agentRuns';
import { i18n } from '@/plugins/i18n';
import { findByText, flush, mount, unmountAll } from '@/testing';
import { resetAgentIo } from '@/workflow/nodes/subflow/agentIo';
import StepDetail from './StepDetail.vue';
import { problem, runOut, stepOut } from './testing/fixtures';

// 步骤输出里的文件（store-v1.md 10.5、12.4）：列出名字和大小，点名字下载

vi.mock('@/api/agentRuns', async (original) => ({
  ...(await original<typeof import('@/api/agentRuns')>()),
  getRun: vi.fn(),
  getRunStep: vi.fn(),
  getRunFile: vi.fn(),
  listRunSteps: vi.fn(),
}));

vi.mock('@/api/agents', async (original) => ({
  ...(await original<typeof import('@/api/agents')>()),
  getAgentIo: vi.fn().mockResolvedValue({ agent_id: 'a-sum', name: '摘要', kind: 'task' }),
}));

const t = i18n.global.t;
const DOC = { id: 'rf_1', name: 'weekly.docx', mime_type: 'application/msword', size: 12_600 };
const COVER = { id: 'rf_2', name: 'cover.png', mime_type: 'image/png', size: 2_202_009 };
const LINK = {
  url: 'https://files.example.com/runs/r1/rf_1?signature=test-signature',
  expires_at: '2026-12-22T02:10:00Z',
  filename: 'weekly.docx',
};

function detailOf(
  step: RunStepOut,
  output: unknown,
  detail: Record<string, unknown> = {},
): RunStepDetailOut {
  return {
    ...step,
    input: step.input_preview,
    output,
    input_truncated: false,
    output_truncated: false,
    detail,
  } as RunStepDetailOut;
}

/** 列出来的文件：输出名、文件名、大小 */
function outputs(root: ParentNode = document): { name: string; files: string[][] }[] {
  return [...root.querySelectorAll('.file-outputs__item')].map((item) => ({
    name: item.querySelector('.file-outputs__name')?.textContent ?? '',
    files: [...item.querySelectorAll('.run-file-list__item')].map((file) =>
      [...file.children].map((part) => part.textContent?.trim() ?? ''),
    ),
  }));
}

function outputJson(): string | null | undefined {
  return [...document.querySelectorAll('.detail-block')]
    .find((block) => block.querySelector('dt')?.textContent?.includes(t('agentRuns.steps.output')))
    ?.querySelector('pre')?.textContent;
}

function messages(): string {
  return [...document.querySelectorAll('.el-message')].map((item) => item.textContent).join('\n');
}

describe('files in the output of a step', () => {
  let click: MockInstance<HTMLAnchorElement['click']>;

  beforeEach(() => {
    click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);
    vi.mocked(getRunFile).mockResolvedValue(LINK);
  });

  afterEach(() => {
    unmountAll();
    resetAgentIo();
    click.mockRestore();
    vi.clearAllMocks();
  });

  function opened(): HTMLAnchorElement | undefined {
    return click.mock.contexts.at(-1) as HTMLAnchorElement | undefined;
  }

  it.each(['agent', 'skill'] as const)(
    'lists the files of an %s step from the full output, the preview may be cut',
    async (type) => {
      const step = stepOut({
        node_id: `${type}_1`,
        node_type: type,
        output_preview: { text: '写好了', files: '[{"id": "rf_1", "na' },
      });
      vi.mocked(getRunStep).mockResolvedValue(
        detailOf(step, { text: '写好了', files: [DOC, COVER] }, { files_skipped: 2 }),
      );
      mount(StepDetail, { runId: 'r1', step });
      await vi.waitFor(() =>
        expect(outputs()).toEqual([
          {
            name: 'files',
            files: [
              ['weekly.docx', '13 KB'],
              ['cover.png', '2.1 MB'],
            ],
          },
        ]),
      );
      expect(outputJson()).toBe(JSON.stringify({ text: '写好了' }, null, 2));
      expect(document.querySelector('.file-outputs__skipped')?.textContent?.trim()).toBe(
        '另有 2 个文件没有保存',
      );
    },
  );

  it('leaves the output as JSON when nothing was produced', async () => {
    const step = stepOut({ output_preview: { text: '好', files: [] } });
    vi.mocked(getRunStep).mockResolvedValue(detailOf(step, step.output_preview));
    mount(StepDetail, { runId: 'r1', step });
    await flush();
    expect(document.querySelector('.file-outputs')).toBeNull();
    expect(outputJson()).toBe(JSON.stringify({ text: '好', files: [] }, null, 2));
  });

  it('lists files other nodes pass on, without asking for the detail', () => {
    const step = stepOut({ node_id: 'end', node_type: 'end', output_preview: { report: DOC } });
    mount(StepDetail, { runId: 'r1', step });
    expect(getRunStep).not.toHaveBeenCalled();
    expect(outputs()).toEqual([{ name: 'report', files: [['weekly.docx', '13 KB']] }]);
    expect(outputJson()).toBeUndefined();
  });

  it('downloads through a link asked for on the run being viewed', async () => {
    const step = stepOut({ node_id: 'end', node_type: 'end', output_preview: { report: DOC } });
    mount(StepDetail, { runId: 'r1', step });
    findByText('weekly.docx', 'button')?.click();
    await vi.waitFor(() => expect(click).toHaveBeenCalledTimes(1));
    expect(getRunFile).toHaveBeenCalledWith('r1', 'rf_1');
    expect(opened()?.href).toBe(LINK.url);
    expect(opened()?.download).toBe('weekly.docx');
    expect(opened()?.rel).toBe('noopener noreferrer');
  });

  it('keeps the second file loading when the first link arrives', async () => {
    const answers: ((link: RunFileLinkOut) => void)[] = [];
    vi.mocked(getRunFile).mockImplementation(
      () => new Promise<RunFileLinkOut>((resolve) => answers.push(resolve)),
    );
    const output = { files: [DOC, COVER] };
    const step = stepOut({ node_id: 'end', node_type: 'end', output_preview: output });
    mount(StepDetail, { runId: 'r1', step });
    const loading = () =>
      ['weekly.docx', 'cover.png'].map((name) =>
        findByText(name, 'button')?.classList.contains('is-loading'),
      );
    findByText('weekly.docx', 'button')?.click();
    findByText('cover.png', 'button')?.click();
    await flush();
    expect(loading()).toEqual([true, true]);
    answers[0]?.(LINK);
    await flush();
    expect(loading()).toEqual([false, true]);
  });

  it('marks characters that cannot be seen in a file name', () => {
    const report = { ...DOC, name: 'weekly\u202ecod.sh' };
    const step = stepOut({ node_id: 'end', node_type: 'end', output_preview: { report } });
    mount(StepDetail, { runId: 'r1', step });
    expect(outputs()).toEqual([{ name: 'report', files: [['weekly\\u202ecod.sh', '13 KB']] }]);
  });

  it.each([
    [404, 'RUN_FILE_NOT_FOUND', '文件不存在'],
    [410, 'RUN_FILE_EXPIRED', '文件已过期'],
  ])('says why on %i %s', async (status, code, message) => {
    vi.mocked(getRunFile).mockRejectedValue(problem(status, code));
    const step = stepOut({ node_id: 'end', node_type: 'end', output_preview: { report: DOC } });
    mount(StepDetail, { runId: 'r1', step });
    findByText('weekly.docx', 'button')?.click();
    await vi.waitFor(() => expect(messages()).toContain(message));
    expect(click).not.toHaveBeenCalled();
  });

  it('does not open a link that is not http', async () => {
    vi.mocked(getRunFile).mockResolvedValue({ ...LINK, url: 'javascript:void(0)' });
    const step = stepOut({ node_id: 'end', node_type: 'end', output_preview: { report: DOC } });
    mount(StepDetail, { runId: 'r1', step });
    findByText('weekly.docx', 'button')?.click();
    await vi.waitFor(() => expect(messages()).toContain(t('agentRuns.files.invalidLink')));
    expect(click).not.toHaveBeenCalled();
  });

  it('files of a child run come from whichever run is being viewed', async () => {
    const subflow = stepOut({
      node_id: 'sub_1',
      node_type: 'subflow',
      output_preview: { report: DOC },
    });
    const inner = stepOut({ id: 'cs1', node_type: 'skill', output_preview: { files: [DOC] } });
    vi.mocked(getRunStep).mockImplementation((runId) =>
      Promise.resolve(
        runId === 'r-child'
          ? detailOf(inner, { files: [DOC] })
          : detailOf(subflow, { report: DOC }, { child_run_id: 'r-child' }),
      ),
    );
    vi.mocked(getRun).mockResolvedValue(runOut({ id: 'r-child', agent_id: 'a-sum' }));
    vi.mocked(listRunSteps).mockResolvedValue([inner]);
    mount(StepDetail, { runId: 'r1', step: subflow });
    // 父运行的步骤里点：用父运行的 id，接口认它的子运行
    findByText('weekly.docx', 'button')?.click();
    await vi.waitFor(() => expect(getRunFile).toHaveBeenCalledWith('r1', 'rf_1'));

    await vi.waitFor(() => expect(findByText(t('agentRuns.steps.childRun'))).toBeDefined());
    findByText(t('agentRuns.steps.childRun'))?.click();
    const expand = await vi.waitFor(() => {
      const icon = document.querySelector<HTMLElement>('.el-drawer .el-table__expand-icon');
      expect(icon).not.toBeNull();
      return icon!;
    });
    expand.click();
    const drawer = document.querySelector<HTMLElement>('.el-drawer')!;
    await vi.waitFor(() => expect(outputs(drawer)).toHaveLength(1));
    findByText('weekly.docx', 'button', drawer)?.click();
    await vi.waitFor(() => expect(getRunFile).toHaveBeenLastCalledWith('r-child', 'rf_1'));
  });
});
