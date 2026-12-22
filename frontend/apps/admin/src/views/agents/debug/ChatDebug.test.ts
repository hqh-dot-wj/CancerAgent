import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  cancelRun,
  createDebugRun,
  getRun,
  listDebugRuns,
  listRunSteps,
  submitConfirmations,
} from '@/api/agentRuns';
import { i18n } from '@/plugins/i18n';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import { fakeDraftEditor, provideFakeEditor } from '@/testing/draftEditor';
import DebugPanel from './DebugPanel.vue';
import { lastStream, resetFakeStreams } from './testing/fakeRunStream';
import {
  agentOf,
  field,
  graphWith,
  pageOf,
  problem,
  runOut,
  SAMPLE_COST,
  SAMPLE_ELAPSED_MS,
  SAMPLE_INPUT_TOKENS,
  SAMPLE_OUTPUT_TOKENS,
  stepOut,
} from './testing/fixtures';
import { confirmationItem, pauseEvents } from './testing/pending';

vi.mock('@/api/agentRuns', async (original) => ({
  ...(await original<typeof import('@/api/agentRuns')>()),
  createDebugRun: vi.fn(),
  cancelRun: vi.fn(),
  getRun: vi.fn(),
  listRunSteps: vi.fn(),
  listDebugRuns: vi.fn(),
  submitConfirmations: vi.fn(),
}));

vi.mock('@agent-platform/chat-ui', async (original) =>
  (await import('./testing/fakeRunStream')).withFakeStream(await original()),
);

const t = i18n.global.t;
const USAGE = {
  input_tokens: SAMPLE_INPUT_TOKENS,
  output_tokens: SAMPLE_OUTPUT_TOKENS,
  cost_cny: SAMPLE_COST,
};
const CITATIONS = [
  {
    paragraph_id: 'p1',
    document_id: 'd1',
    document_name: '售后制度.pdf',
    kb_id: 'kb1',
    title_path: ['第三章', '退货'],
    page_start: 4,
    page_end: 5,
    score: 0.9123,
  },
  { paragraph_id: 'p2', document_id: 'd2', document_name: '常见问题.docx', kb_id: 'kb1' },
];

function mountChat(editor = fakeDraftEditor(), actions = ['view', 'edit']) {
  return mount(
    DebugPanel,
    { agent: agentOf('chat', actions) },
    {},
    {
      provide: [provideFakeEditor(editor)],
    },
  );
}

function composer(): HTMLTextAreaElement {
  return document.querySelector<HTMLTextAreaElement>(
    'textarea[name="query"]',
  ) as HTMLTextAreaElement;
}

function pressEnter(shiftKey = false): void {
  composer().dispatchEvent(
    new KeyboardEvent('keydown', { key: 'Enter', shiftKey, bubbles: true, cancelable: true }),
  );
}

async function ask(text: string): Promise<void> {
  typeInto(composer(), text);
  pressEnter();
  await flush();
}

function answerText(): string {
  return [...document.querySelectorAll('.answer-markdown')]
    .map((node) => node.textContent.trim())
    .join('');
}

function endRun(extra: Record<string, unknown> = {}): void {
  lastStream().push('run.end', {
    status: 'succeeded',
    elapsed_ms: SAMPLE_ELAPSED_MS,
    usage: USAGE,
    ...extra,
  });
}

describe('chat debug', () => {
  beforeEach(() => {
    resetFakeStreams();
    vi.mocked(createDebugRun).mockResolvedValue({ run_id: 'r1', debug_session_id: 's1' });
    vi.mocked(cancelRun).mockResolvedValue(undefined);
    vi.mocked(listDebugRuns).mockResolvedValue(pageOf([]));
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('sends on Enter, keeps Shift+Enter for new lines and streams the answer', async () => {
    mountChat();
    await flush();
    expect(findByText(t('agentRuns.debug.send'))?.hasAttribute('disabled')).toBe(true);

    typeInto(composer(), '退货怎么办理？');
    pressEnter(true);
    await flush();
    expect(createDebugRun).not.toHaveBeenCalled();

    pressEnter();
    await flush();
    expect(vi.mocked(createDebugRun).mock.calls[0]?.[1]).toMatchObject({
      inputs: { query: '退货怎么办理？' },
      mode: 'full',
    });
    expect(composer().value).toBe('');
    expect(document.querySelector('.chat-turn__query')?.textContent).toBe('退货怎么办理？');
    expect(findByText(t('agentRuns.debug.stop'))).toBeDefined();

    lastStream().push('run.start', { run_id: 'r1', agent_id: 'a1', kind: 'chat', debug: true });
    lastStream().push('delta', { node_id: 'answer', text: '七天内' });
    lastStream().push('delta', { node_id: 'answer', text: '可以退货' });
    await vi.waitFor(() => expect(answerText()).toBe('七天内可以退货'));
    expect(document.querySelector('.run-summary')?.textContent).toContain(
      t('agentRuns.status.running'),
    );

    endRun({ answer: '七天内可以退货' });
    await vi.waitFor(() => {
      const summary = document.querySelector('.run-summary')?.textContent ?? '';
      expect(summary).toContain(t('agentRuns.status.succeeded'));
      expect(summary).toContain('耗时 3.2 秒');
    });
    const readouts = document.querySelector('.run-readouts')?.textContent ?? '';
    expect(readouts).toContain('输入 1,024 tokens');
    expect(readouts).toContain('输出 256 tokens');
    expect(readouts).toContain('花费 0.012 元');
    expect(findByText(t('agentRuns.debug.send'))).toBeDefined();
  });

  it('keeps citations collapsed until asked', async () => {
    mountChat();
    await ask('退货怎么办理？');
    lastStream().push('retrieval.done', { node_id: 'agent', citations: CITATIONS });
    lastStream().push('retrieval.done', { node_id: 'agent', citations: [CITATIONS[0]] });
    await flush();

    const toggle = findByText(t('agentRuns.citations.toggle', { n: 2 }));
    expect(toggle?.getAttribute('aria-expanded')).toBe('false');
    expect(document.querySelector('.citation-list__items')).toBeNull();

    toggle?.click();
    await flush();
    const items = [...document.querySelectorAll('.citation-list__item')].map(
      (item) => item.textContent,
    );
    expect(items).toHaveLength(2);
    expect(items[0]).toContain('售后制度.pdf');
    expect(items[0]).toContain('第三章 / 退货');
    expect(items[0]).toContain('第 4–5 页');
    expect(items[0]).toContain('分数 0.912');
    expect(items[1]).toContain('常见问题.docx');
  });

  it('shows the answer of run.end when no delta came (an expired stream)', async () => {
    mountChat();
    await ask('你好');
    endRun({ answer: '**你好**，有什么可以帮你？' });
    await vi.waitFor(() => expect(answerText()).toContain('有什么可以帮你？'));
  });

  it('stops a running answer and waits for run.end', async () => {
    mountChat();
    await ask('写一首长诗');
    lastStream().push('run.start', { run_id: 'r1', agent_id: 'a1', kind: 'chat', debug: true });
    await flush();

    findByText(t('agentRuns.debug.stop'))?.click();
    await flush();
    expect(cancelRun).toHaveBeenCalledWith('r1');
    expect(findByText(t('agentRuns.debug.stop'))?.classList.contains('is-loading')).toBe(true);

    lastStream().push('run.end', { status: 'cancelled', elapsed_ms: 800 });
    await vi.waitFor(() =>
      expect(document.querySelector('.run-summary')?.textContent).toContain(
        t('agentRuns.status.cancelled'),
      ),
    );
    expect(findByText(t('agentRuns.debug.send'))).toBeDefined();
  });

  it('starts a new session that the server creates on the next turn', async () => {
    mountChat();
    await flush();
    const reset = () => findByText(t('agentRuns.debug.newSession'));
    expect(reset()?.hasAttribute('disabled')).toBe(true);

    await ask('第一轮');
    endRun();
    await flush();
    await ask('第二轮');
    expect(vi.mocked(createDebugRun).mock.calls[1]?.[1].debug_session_id).toBe('s1');
    endRun();
    await flush();
    expect(document.querySelectorAll('.chat-turn')).toHaveLength(2);

    reset()?.click();
    await flush();
    expect(document.querySelectorAll('.chat-turn')).toHaveLength(0);
    await ask('新的开始');
    expect(vi.mocked(createDebugRun).mock.calls[2]?.[1].debug_session_id).toBeNull();
  });

  it('sends the declared inputs every turn and marks the invalid one', async () => {
    const editor = fakeDraftEditor({
      graph: graphWith('chat', [field('lang', 'string', { label: '语言', required: true })]),
    });
    mountChat(editor);
    await flush();
    const header = document.querySelector<HTMLElement>('.el-collapse-item__header');
    expect(header?.textContent).toContain(t('agentRuns.debug.inputs'));
    expect(header?.getAttribute('aria-expanded')).toBe('false');

    vi.mocked(createDebugRun).mockRejectedValueOnce(
      problem(400, 'RUN_INPUT_INVALID', '缺少必填输入：语言', { field: 'lang' }),
    );
    await ask('你好');
    await vi.waitFor(() =>
      expect(document.querySelector('.el-form-item__error')?.textContent).toContain(
        '缺少必填输入：语言',
      ),
    );
    // 错误在收起的「输入」区里时展开它；没发出去的问题留在输入框里
    expect(header?.getAttribute('aria-expanded')).toBe('true');
    expect(composer().value).toBe('你好');

    typeInto(document.querySelector('textarea[name="lang"]') as HTMLTextAreaElement, '英文');
    await flush();
    // 错误文字有离开动画，看表单项的状态
    expect(document.querySelector('.el-form-item.is-error')).toBeNull();
    pressEnter();
    await flush();
    expect(vi.mocked(createDebugRun).mock.calls[1]?.[1].inputs).toEqual({
      lang: '英文',
      query: '你好',
    });
  });

  it('shows the error code text and retries with the same question', async () => {
    mountChat();
    await ask('退货怎么办理？');
    lastStream().push('run.error', {
      status: 'failed',
      code: 'MODEL_UNAVAILABLE',
      message: 'all candidates are rate limited',
      retryable: true,
    });
    await flush();
    const summary = document.querySelector('.run-summary')?.textContent ?? '';
    expect(summary).toContain(t('agentRuns.status.failed'));
    expect(summary).toContain(t('agentRuns.errorCodes.MODEL_UNAVAILABLE'));

    vi.mocked(createDebugRun).mockResolvedValue({ run_id: 'r2', debug_session_id: 's1' });
    findByText(t('agentRuns.debug.retry'))?.click();
    await flush();
    expect(vi.mocked(createDebugRun).mock.calls[1]?.[1].inputs).toEqual({
      query: '退货怎么办理？',
    });
    expect(document.querySelectorAll('.chat-turn')).toHaveLength(1);

    lastStream().push('run.error', {
      status: 'interrupted',
      code: 'SOMETHING_NEW',
      message: '后端的说明',
      retryable: false,
    });
    await flush();
    expect(document.querySelector('.run-summary')?.textContent).toContain('后端的说明');
    expect(findByText(t('agentRuns.debug.retry'))).toBeUndefined();
  });

  it('opens the run details from the end of an answer', async () => {
    vi.mocked(getRun).mockResolvedValue(runOut());
    vi.mocked(listRunSteps).mockResolvedValue([stepOut()]);
    mountChat();
    await ask('你好');
    endRun();
    await flush();

    findByText(t('agentRuns.debug.detail'))?.click();
    await flush();
    expect(getRun).toHaveBeenCalledWith('r1', expect.any(AbortSignal));
    expect(listRunSteps).toHaveBeenCalledWith('r1', expect.any(AbortSignal));
    await vi.waitFor(() =>
      expect(document.querySelectorAll('.run-steps .el-table__row')).toHaveLength(1),
    );
  });

  it('switches to the history and back without losing the conversation', async () => {
    mountChat();
    await ask('你好');
    endRun({ answer: '你好！' });
    await flush();

    const history = findByText(t('agentRuns.debug.history'));
    history?.click();
    await flush();
    expect(history?.getAttribute('aria-pressed')).toBe('true');
    expect(listDebugRuns).toHaveBeenCalledWith('a1', { cursor: undefined });
    expect(findByText(t('agentRuns.debug.newSession'))).toBeUndefined();

    history?.click();
    await flush();
    expect(document.querySelectorAll('.chat-turn')).toHaveLength(1);
  });

  it('is not there without edit', async () => {
    mountChat(fakeDraftEditor(), ['view']);
    await flush();
    expect(document.querySelector('.debug-panel')).toBeNull();
  });

  it('lists the pending items after the answer of the last turn and handles them there', async () => {
    vi.mocked(submitConfirmations).mockResolvedValue({ pending: [] });
    mountChat();
    await flush();
    await ask('帮我下单');
    lastStream().push('run.start', { run_id: 'r1', agent_id: 'a1', kind: 'chat', debug: true });
    for (const [type, data] of pauseEvents([confirmationItem('c1')])) {
      lastStream().push(type, data);
    }
    await vi.waitFor(() => expect(document.querySelector('.confirmation-card')).not.toBeNull());
    const turn = document.querySelector('.chat-debug__messages .chat-turn');
    const card = document.querySelector('.chat-debug__messages .confirmation-card');
    expect(turn?.compareDocumentPosition(card as Node)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);

    findByText(t('agentRuns.pending.approve'))?.click();
    expect(submitConfirmations).toHaveBeenCalledWith('r1', [{ item_id: 'c1', approved: true }]);
    await vi.waitFor(() => expect(document.querySelector('.confirmation-card')).toBeNull());
    // 停着、恢复以后都还在运行中
    expect(findByText(t('agentRuns.debug.stop'))).toBeDefined();
  });
});
