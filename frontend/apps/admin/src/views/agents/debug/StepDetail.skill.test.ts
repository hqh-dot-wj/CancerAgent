import type { ToolCallState } from '@agent-platform/chat-ui';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { getRunStep, type RunStepDetailOut, type RunStepOut } from '@/api/agentRuns';
import { i18n } from '@/plugins/i18n';
import { findByText, flush, mount, unmountAll } from '@/testing';
import StepDetail from './StepDetail.vue';
import { stepOut } from './testing/fixtures';

// 步骤详情里技能的调用（store-v1.md 10.4、12.4）

vi.mock('@/api/agentRuns', async (original) => ({
  ...(await original<typeof import('@/api/agentRuns')>()),
  getRunStep: vi.fn(),
}));

const t = i18n.global.t;
const status = (name: string) => t(`agentRuns.toolCalls.status.${name}`);

/** 后端给的 skill：键总是齐的，用不上的是 null */
const BLANK = {
  path: null,
  script: null,
  args: null,
  args_truncated: null,
  files: null,
  exit_code: null,
  stdout: null,
  stderr: null,
  stdout_truncated: null,
  stderr_truncated: null,
  changes: null,
  changes_truncated: null,
};
const NAME = 'weekly-report';
const GUIDE = '# 周报\n先读 references/format.md';

function callOf(id: string, extra: Record<string, unknown>): Record<string, unknown> {
  return {
    call_id: id,
    binding_id: 'bind_sk',
    operation: null,
    status: 'succeeded',
    elapsed_ms: 20,
    result_preview: null,
    error: null,
    ...extra,
  };
}

const ACTIVATE = callOf('c1', {
  function_name: 'activate_skill',
  arguments: { skill: NAME },
  result_preview: GUIDE,
  skill: { ...BLANK, action: 'activate', name: NAME },
});
const READ = callOf('c2', {
  function_name: 'read_skill_file',
  arguments: { skill: NAME, path: 'references/format.md' },
  result_preview: '标题用一级',
  skill: { ...BLANK, action: 'read', name: NAME, path: 'references/format.md' },
});

function runCall(
  id: string,
  skill: Record<string, unknown>,
  extra: Record<string, unknown> = {},
): Record<string, unknown> {
  return callOf(id, {
    function_name: 'run_skill_script',
    operation: 'render',
    skill: { ...BLANK, action: 'run', name: NAME, script: 'render', ...skill },
    ...extra,
  });
}

const RENDER = runCall(
  'c3',
  {
    args: ['--title', '第 51 周 周报'],
    args_truncated: false,
    files: ['inputs/draft.md'],
    exit_code: 0,
    stdout: 'wrote 1 file\n',
    stderr: '',
    stdout_truncated: false,
    stderr_truncated: false,
    changes: [
      { path: 'outputs/weekly.docx', size: 12_600, kind: 'added' },
      { path: 'inputs/draft.md', size: 300, kind: 'modified' },
      { path: 'tmp/cache.json', size: 10, kind: 'deleted' },
    ],
    changes_truncated: false,
  },
  {
    elapsed_ms: 1200,
    arguments: { args: ['--title', '第 51 周 周报'], files: { 'inputs/draft.md': '正文' } },
    result_preview: '退出码：0\n标准输出：\nwrote 1 file',
  },
);

interface Item {
  name: string;
  action: string;
  code: string;
  tags: string[];
  labels: string[];
}

function rows(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>('.tool-call-list__item')];
}

function text(root: Element | undefined, selector: string): string {
  return root?.querySelector(selector)?.textContent?.trim() ?? '';
}

function items(): Item[] {
  return rows().map((row) => ({
    name: text(row, '.tool-call-list__name'),
    action: text(row, '.tool-call-list__action'),
    code: text(row, '.tool-call-list__operation'),
    tags: [...row.querySelectorAll('.tool-call-list__head .el-tag')].map(
      (tag) => tag.textContent?.trim() ?? '',
    ),
    labels: [...row.querySelectorAll('.detail-block__label')].map(
      (label) => label.textContent?.trim() ?? '',
    ),
  }));
}

/** 这一行里某一栏的内容 */
function blockOf(row: HTMLElement | undefined, label: string): HTMLElement | null | undefined {
  return [...(row?.querySelectorAll('.detail-block') ?? [])]
    .find((block) => text(block, '.detail-block__label').startsWith(label))
    ?.querySelector<HTMLElement>('.detail-block__value');
}

function linesIn(block: HTMLElement | null | undefined): (string | null)[] {
  return [...(block?.querySelectorAll('li') ?? [])].map((line) => line.textContent);
}

async function show(toolCalls: unknown[], step: RunStepOut = stepOut()): Promise<void> {
  vi.mocked(getRunStep).mockResolvedValue({
    ...step,
    input: step.input_preview,
    output: step.output_preview,
    input_truncated: false,
    output_truncated: false,
    detail: { tool_calls: toolCalls },
  } as RunStepDetailOut);
  mount(StepDetail, { runId: 'r1', step });
  await vi.waitFor(() => expect(rows()).toHaveLength(toolCalls.length));
}

describe('step detail with skill calls', () => {
  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('lists them among the other calls in order, named after the skill and what it did', async () => {
    const search = callOf('c0', { function_name: 'search_orders', operation: 'search' });
    await show([ACTIVATE, search, READ, RENDER]);
    expect(items().map(({ name, action, code, tags }) => [name, action, code, tags])).toEqual([
      [NAME, '激活', '', [status('succeeded')]],
      ['search_orders', '', 'search', [status('succeeded')]],
      [NAME, '读取', 'references/format.md', [status('succeeded')]],
      [NAME, '运行', 'render', [status('succeeded'), '退出码 0']],
    ]);
    // 技能节点的步骤一样取
    unmountAll();
    await show([READ], stepOut({ node_id: 'skill_1', node_type: 'skill' }));
    expect(items()[0]?.action).toBe('读取');
  });

  it('keeps what was read folded until it is opened', async () => {
    await show([ACTIVATE, READ]);
    // 技能名、路径已经在标题行，不再列参数
    expect(items().map((item) => item.labels)).toEqual([['结果'], ['结果']]);
    expect(rows()[0]?.textContent).not.toContain('先读');
    const toggle = findByText('结果', 'button', rows()[0]);
    expect(toggle?.getAttribute('aria-expanded')).toBe('false');
    toggle?.click();
    await flush();
    expect(toggle?.getAttribute('aria-expanded')).toBe('true');
    expect(blockOf(rows()[0], '结果')?.textContent).toBe(GUIDE);
    expect(rows()[1]?.textContent).not.toContain('标题用一级');
  });

  it('shows what a script got and did, without repeating arguments and result', async () => {
    await show([RENDER]);
    const row = rows()[0];
    expect(items()[0]?.labels).toEqual(['命令行参数', '写入的文件', '标准输出', '工作区的变化']);
    expect(linesIn(blockOf(row, '命令行参数'))).toEqual(['--title', '第 51 周 周报']);
    expect(linesIn(blockOf(row, '写入的文件'))).toEqual(['inputs/draft.md']);
    expect(blockOf(row, '标准输出')?.textContent).toBe('wrote 1 file\n');
    const changes = [...(blockOf(row, '工作区的变化')?.querySelectorAll('li') ?? [])];
    expect(
      changes.map((item) => [...item.children].map((part) => part.textContent.trim())),
    ).toEqual([
      ['新增', 'outputs/weekly.docx', '13 KB'],
      ['修改', 'inputs/draft.md', '1 KB'],
      ['删除', 'tmp/cache.json'],
    ]);
    expect(row?.textContent).toContain('1.2 秒');
  });

  it('marks a non-zero exit code red and truncated parts as such', async () => {
    const cut = t('agentRuns.steps.truncated');
    await show([
      runCall('c0', {
        args: ['--all'],
        args_truncated: true,
        exit_code: 0,
        stdout: 'ok',
        changes: [{ path: 'outputs/1.txt', size: 1, kind: 'added' }],
        changes_truncated: true,
      }),
      runCall('c1', {
        args: [],
        files: [],
        exit_code: 2,
        stdout: '',
        stderr: 'Traceback …',
        stderr_truncated: true,
        changes: [],
      }),
    ]);
    expect(items()[0]?.labels).toEqual([`命令行参数${cut}`, '标准输出', `工作区的变化${cut}`]);
    // 脚本跑完就是成功，退出码另写
    expect(items()[1]).toMatchObject({
      tags: [status('succeeded'), '退出码 2'],
      labels: [`标准错误${cut}`],
    });
    const exit = rows()[1]?.querySelectorAll('.tool-call-list__head .el-tag')[1];
    expect(exit?.className).toContain('el-tag--danger');
  });

  it('shows what was asked for when a script was not run', async () => {
    const asked = { args: ['--publish'], files: ['inputs/a.md'] };
    const error = { code: 'TOOL_REJECTED', message: '用户拒绝' };
    await show(
      [
        runCall('c1', asked, { status: 'rejected', elapsed_ms: 0, error }),
        runCall('c2', asked, { status: 'timeout', error: { code: 'TOOL_TIMEOUT', message: '' } }),
        // 步骤已经失败：还在等确认的不会再执行
        runCall('c3', asked, { status: 'pending', elapsed_ms: 0 }),
      ],
      stepOut({ status: 'failed' }),
    );
    expect(items().map(({ tags, labels }) => [tags, labels])).toEqual([
      [[status('rejected')], ['命令行参数', '写入的文件', '错误']],
      [[status('timeout')], ['命令行参数', '写入的文件', '错误']],
      [[status('skipped')], ['命令行参数', '写入的文件']],
    ]);
    expect(rows()[0]?.querySelector('.tool-call-list__elapsed')).toBeNull();
    expect(rows()[0]?.textContent).toContain('用户拒绝');
  });

  it('falls back to what the model sent when it does not fit', async () => {
    const error = { code: 'TOOL_ARGUMENTS_INVALID', message: 'args 应为数组' };
    const failed = { status: 'failed', error };
    const wrong = { skill: NAME, script: 'render', args: '--title x' };
    await show([
      runCall('c1', {}, { ...failed, operation: null, arguments: wrong }),
      runCall('c2', { script: null }, { ...failed, arguments: '{"skill": "weekly' }),
      // 参数太长时只剩截断的文本，分栏列出来的已经够了
      runCall('c3', { args: ['--all'], exit_code: 0 }, { arguments: '{"args": ["--all"], "fi' }),
      // 名字认不出来：写函数名
      callOf('c4', {
        ...failed,
        function_name: 'activate_skill',
        arguments: { skill: 7 },
        skill: { ...BLANK, action: 'activate', name: '' },
      }),
    ]);
    expect(blockOf(rows()[0], '参数')?.textContent).toBe(JSON.stringify(wrong, null, 2));
    expect(blockOf(rows()[1], '参数')?.textContent).toBe('{"skill": "weekly');
    expect(items()[2]?.labels).toEqual(['命令行参数']);
    expect(items()[3]?.name).toBe('activate_skill');
    expect(items()[3]?.labels).toEqual(['参数', '错误']);
  });

  it('shows the calls of a running node from the stream', async () => {
    const live = (callId: string, extra: Partial<ToolCallState>): ToolCallState => ({
      callId,
      bindingId: 'bind_sk',
      operation: null,
      agentId: null,
      childRunId: null,
      skill: null,
      argumentsPreview: null,
      status: 'succeeded',
      elapsedMs: 20,
      resultPreview: null,
      ...extra,
    });
    const args = { args: ['--title'], files: { 'inputs/draft.md': '正文' } };
    mount(StepDetail, {
      runId: 'r1',
      step: stepOut({ status: 'running' }),
      liveToolCalls: [
        live('c1', {
          skill: { action: 'activate', name: NAME, path: null, script: null },
          argumentsPreview: { skill: NAME },
          resultPreview: GUIDE,
        }),
        live('c2', {
          operation: 'render',
          skill: { action: 'run', name: NAME, path: null, script: 'render' },
          argumentsPreview: args,
          status: 'pending',
        }),
      ],
    });
    await flush();
    expect(getRunStep).not.toHaveBeenCalled();
    expect(items()).toEqual([
      { name: NAME, action: '激活', code: '', tags: [status('succeeded')], labels: ['结果'] },
      // 事件里没有分开的 args、files，列参数原文
      { name: NAME, action: '运行', code: 'render', tags: [status('pending')], labels: ['参数'] },
    ]);
    expect(blockOf(rows()[1], '参数')?.textContent).toBe(JSON.stringify(args, null, 2));
  });
});
