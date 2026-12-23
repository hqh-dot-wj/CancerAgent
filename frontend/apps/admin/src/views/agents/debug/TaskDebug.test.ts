import { EMPTY_VALUE } from '@agent-platform/shared';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cancelRun, createDebugRun, getRunFile, submitHumanInput } from '@/api/agentRuns';
import { i18n } from '@/plugins/i18n';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import { fakeDraftEditor, provideFakeEditor } from '@/testing/draftEditor';
import type { FieldDecl } from '@/workflow/dsl/types';
import DebugPanel from './DebugPanel.vue';
import { lastStream, resetFakeStreams } from './testing/fakeRunStream';
import { agentOf, field, graphWith, problem, SAMPLE_ELAPSED_MS } from './testing/fixtures';
import { humanInputItem, pauseEvents } from './testing/pending';

vi.mock('@/api/agentRuns', async (original) => ({
  ...(await original<typeof import('@/api/agentRuns')>()),
  createDebugRun: vi.fn(),
  cancelRun: vi.fn(),
  getRunFile: vi.fn(),
  submitHumanInput: vi.fn(),
}));

vi.mock('@agent-platform/chat-ui', async (original) =>
  (await import('./testing/fakeRunStream')).withFakeStream(await original()),
);

const t = i18n.global.t;
const COUNT_DEFAULT = 3;
const FIELDS: FieldDecl[] = [
  field('topic', 'string', { label: '主题', required: true, description: '要写的主题' }),
  field('count', 'number', { label: '条数', default: { value: COUNT_DEFAULT } }),
  field('formal', 'boolean', { label: '正式' }),
  field('tags', 'array[string]', { label: '标签' }),
  field('tone', 'string', { label: '语气', options: ['简洁', '详细'] }),
];

function mountTask(inputs: FieldDecl[] = FIELDS, readonly = false) {
  const editor = fakeDraftEditor({ graph: graphWith('task', inputs), readonly });
  return mount(
    DebugPanel,
    { agent: agentOf('task') },
    {},
    { provide: [provideFakeEditor(editor)] },
  );
}

function control<T extends HTMLElement = HTMLInputElement>(name: string): T {
  const found = document.querySelector<T>(`[name="${name}"]`);
  if (!found) {
    throw new Error(`没有 name=${name} 的控件`);
  }
  return found;
}

function runButton(): HTMLElement | undefined {
  return findByText(t('agentRuns.debug.run'), 'button');
}

function outputs(): Array<{ name: string; text: string; structured: boolean }> {
  return [...document.querySelectorAll('.task-result__output')].map((item) => ({
    name: item.querySelector('dt')?.textContent ?? '',
    text: item.querySelector('dd')?.textContent ?? '',
    structured: item.querySelector('dd')?.classList.contains('is-structured') ?? false,
  }));
}

async function fillAndRun(): Promise<void> {
  typeInto(control<HTMLTextAreaElement>('topic'), '年假制度\n第二行');
  const count = control('count');
  typeInto(count, '5');
  count.dispatchEvent(new Event('change'));
  document.querySelector<HTMLElement>('.el-switch')?.click();
  const tags = control('tags');
  typeInto(tags, 'HR');
  tags.dispatchEvent(
    new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }),
  );
  await flush();
  runButton()?.click();
  await flush();
}

describe('task debug', () => {
  beforeEach(() => {
    resetFakeStreams();
    vi.mocked(createDebugRun).mockResolvedValue({ run_id: 'r1', debug_session_id: 's1' });
    vi.mocked(cancelRun).mockResolvedValue(undefined);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('builds the form from the inputs of the start node', async () => {
    mountTask();
    await flush();

    const labels = [...document.querySelectorAll('.el-form-item__label')].map(
      (node) => node.textContent,
    );
    expect(labels).toEqual(['主题', '条数', '正式', '标签', '语气']);
    expect(control('topic').tagName).toBe('TEXTAREA');
    expect(control('topic').getAttribute('placeholder')).toBe('要写的主题');
    expect(control('count').closest('.el-input-number')).not.toBeNull();
    expect(control<HTMLInputElement>('count').value).toBe(String(COUNT_DEFAULT));
    expect(document.querySelector('[role="switch"]')?.getAttribute('aria-checked')).toBe('false');
    expect(control('tags').closest('.tag-list-input')).not.toBeNull();
    expect(document.querySelector('.el-select')).not.toBeNull();
    // 新会话只在对话型里有
    expect(findByText(t('agentRuns.debug.newSession'))).toBeUndefined();
  });

  it('runs with the filled inputs and lists the outputs', async () => {
    mountTask();
    await flush();
    await fillAndRun();

    expect(vi.mocked(createDebugRun).mock.calls[0]?.[1].inputs).toEqual({
      topic: '年假制度\n第二行',
      count: 5,
      formal: true,
      tags: ['HR'],
    });
    expect(findByText(t('agentRuns.debug.stop'))).toBeDefined();
    expect(runButton()).toBeUndefined();

    lastStream().push('run.start', { run_id: 'r1', agent_id: 'a1', kind: 'task', debug: true });
    lastStream().push('run.end', {
      status: 'succeeded',
      outputs: { text: '第一行\n第二行', items: [{ a: 1 }], score: 0.5, none: null },
      elapsed_ms: SAMPLE_ELAPSED_MS,
    });
    await flush();

    expect(outputs()).toEqual([
      { name: 'text', text: '第一行\n第二行', structured: false },
      { name: 'items', text: JSON.stringify([{ a: 1 }], null, 2), structured: true },
      { name: 'score', text: '0.5', structured: false },
      { name: 'none', text: EMPTY_VALUE, structured: false },
    ]);
    expect(document.querySelector('.run-summary')?.textContent).toContain('耗时 3.2 秒');
    expect(runButton()).toBeDefined();
  });

  it('lists outputs that are files as downloads of this run', async () => {
    const doc = { id: 'rf_1', name: 'weekly.docx', mime_type: 'application/msword', size: 12_600 };
    const cover = { id: 'rf_2', name: 'cover.png', mime_type: 'image/png', size: 300 };
    vi.mocked(getRunFile).mockResolvedValue({
      url: 'https://files.example.com/rf_2',
      expires_at: '2026-12-22T02:10:00Z',
      filename: 'cover.png',
    });
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(() => undefined);
    mountTask([]);
    await flush();
    runButton()?.click();
    await flush();
    // 流已过期、只收到终止事件时 state 里没有运行 id：下载用调试面板记着的
    lastStream().push('run.end', {
      status: 'succeeded',
      outputs: { report: doc, files: [doc, cover], items: [doc, 'x'] },
      elapsed_ms: 10,
    });
    await flush();

    const files = [...document.querySelectorAll('.task-result__files')].map((item) =>
      [...item.querySelectorAll('.run-file-list__item')].map((file) => file.textContent?.trim()),
    );
    expect(files).toEqual([['weekly.docx13 KB'], ['weekly.docx13 KB', 'cover.png1 KB']]);
    // 不全是文件的数组照旧是 JSON
    expect(outputs()[2]).toMatchObject({ name: 'items', structured: true });

    findByText('cover.png', 'button')?.click();
    await vi.waitFor(() => expect(click).toHaveBeenCalledTimes(1));
    expect(getRunFile).toHaveBeenCalledWith('r1', 'rf_2');
    click.mockRestore();
  });

  it('stops a running task', async () => {
    mountTask();
    await flush();
    await fillAndRun();
    lastStream().push('run.start', { run_id: 'r1', agent_id: 'a1', kind: 'task', debug: true });
    lastStream().push('node.start', { node_id: 'agent', node_type: 'agent', step_id: 'st1' });
    await flush();

    findByText(t('agentRuns.debug.stop'))?.click();
    await flush();
    expect(cancelRun).toHaveBeenCalledWith('r1');
    lastStream().push('run.end', { status: 'cancelled', elapsed_ms: 500 });
    await flush();
    expect(document.querySelector('.run-summary')?.textContent).toContain(
      t('agentRuns.status.cancelled'),
    );
  });

  it('marks the input the server rejected, or says it next to the button', async () => {
    mountTask();
    await flush();
    vi.mocked(createDebugRun)
      .mockRejectedValueOnce(
        problem(400, 'RUN_INPUT_INVALID', '缺少必填输入：主题', { field: 'topic' }),
      )
      .mockRejectedValueOnce(
        problem(400, 'RUN_INPUT_INVALID', '未声明的输入：extra', { field: 'extra' }),
      );

    runButton()?.click();
    await vi.waitFor(() =>
      expect(document.querySelector('.el-form-item.is-error')?.textContent).toContain(
        '缺少必填输入：主题',
      ),
    );
    expect(document.querySelector('.el-form-item.is-error .el-form-item__label')?.textContent).toBe(
      '主题',
    );

    runButton()?.click();
    await vi.waitFor(() =>
      expect(document.querySelector('.task-debug__problem')?.textContent).toBe(
        '未声明的输入：extra',
      ),
    );
    expect(document.querySelector('.el-form-item.is-error')).toBeNull();
  });

  it('retries a retryable failure with the same inputs', async () => {
    mountTask([field('topic', 'string', { label: '主题' })]);
    await flush();
    typeInto(control<HTMLTextAreaElement>('topic'), '年假');
    runButton()?.click();
    await flush();
    lastStream().push('run.error', {
      status: 'failed',
      code: 'NODE_TIMEOUT',
      message: 'node agent timed out',
      retryable: true,
      node_id: 'agent',
    });
    await flush();
    expect(document.querySelector('.run-summary')?.textContent).toContain(
      t('agentRuns.errorCodes.NODE_TIMEOUT'),
    );

    typeInto(control<HTMLTextAreaElement>('topic'), '改过的');
    vi.mocked(createDebugRun).mockResolvedValue({ run_id: 'r2', debug_session_id: 's1' });
    findByText(t('agentRuns.debug.retry'))?.click();
    await flush();
    expect(vi.mocked(createDebugRun).mock.calls[1]?.[1].inputs).toEqual({ topic: '年假' });
  });

  it('runs without a form when nothing is declared, and not at all when read-only', async () => {
    mountTask([]);
    await flush();
    expect(document.querySelector('.input-fields')).toBeNull();
    runButton()?.click();
    await flush();
    expect(vi.mocked(createDebugRun).mock.calls[0]?.[1].inputs).toEqual({});
    unmountAll();

    mountTask(FIELDS, true);
    await flush();
    expect(runButton()?.hasAttribute('disabled')).toBe(true);
  });

  it('puts the pending items above the result and sends the form', async () => {
    vi.mocked(submitHumanInput).mockResolvedValue({ pending: [] });
    mountTask([]);
    await flush();
    runButton()?.click();
    await flush();
    lastStream().push('run.start', { run_id: 'r1', agent_id: 'a1', kind: 'task', debug: true });
    for (const [type, data] of pauseEvents([humanInputItem('h1', { content: '请审核' })])) {
      lastStream().push(type, data);
    }
    await vi.waitFor(() => expect(document.querySelector('.human-input-card')).not.toBeNull());
    const card = document.querySelector('.human-input-card');
    const result = document.querySelector('.task-result');
    expect(card?.compareDocumentPosition(result as Node)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);

    findByText('通过')?.click();
    expect(submitHumanInput).toHaveBeenCalledWith('r1', {
      item_id: 'h1',
      action_id: 'approve',
      values: {},
    });
    await vi.waitFor(() => expect(document.querySelector('.human-input-card')).toBeNull());
  });
});
