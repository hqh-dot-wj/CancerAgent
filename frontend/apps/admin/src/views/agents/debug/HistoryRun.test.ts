import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getRun, type PendingItem, type RunOut, submitConfirmations } from '@/api/agentRuns';
import { i18n } from '@/plugins/i18n';
import { findByText, flush, mount, unmountAll } from '@/testing';
import HistoryRun from './HistoryRun.vue';
import { lastStream, openedStreams, resetFakeStreams } from './testing/fakeRunStream';
import { listItem, runOut } from './testing/fixtures';
import { confirmationItem, humanInputItem, pauseEvents } from './testing/pending';

vi.mock('@/api/agentRuns', async (original) => ({
  ...(await original<typeof import('@/api/agentRuns')>()),
  getRun: vi.fn(),
  submitConfirmations: vi.fn(),
}));

vi.mock('@agent-platform/chat-ui', async (original) =>
  (await import('./testing/fakeRunStream')).withFakeStream(await original()),
);

const t = i18n.global.t;
// 一次停下两项：c1 已经在别处处理过，接口只剩 c2
const DONE_ELSEWHERE = confirmationItem('c1', { title: '创建订单' });
const LEFT = confirmationItem('c2', { title: '发通知' });
// 确认卡片的标题带工具名（admin-agent-v1.md 18.2）
const DONE_HEADING = '订单系统 / 创建订单';
const LEFT_HEADING = '订单系统 / 发通知';

function pausedRun(pending: PendingItem[]): RunOut {
  return runOut({ status: 'paused', ended_at: null, inputs: { query: '下单' }, pending });
}

function open(kind: 'chat' | 'task' = 'chat') {
  return mount(HistoryRun, {
    item: listItem({ id: 'r1', status: 'paused' }),
    kind,
    graph: null,
  });
}

/** 从头重放：开始、智能体节点开始，再停在 items 上 */
function replay(items: readonly PendingItem[]): void {
  const stream = lastStream();
  stream.push('run.start', { run_id: 'r1', agent_id: 'a1', kind: 'chat', debug: true });
  stream.push('node.start', { node_id: 'agent', node_type: 'agent', step_id: 's1', attempt: 1 });
  for (const [type, data] of pauseEvents(items)) {
    stream.push(type, data);
  }
}

/** 卡片的标题，不含确认卡片里的操作名 */
function cardTitles(): string[] {
  return [...document.querySelectorAll('.pending-card__title')].map((node) => {
    const operation = node.querySelector('code')?.textContent ?? '';
    return (node.textContent ?? '').replace(operation, '').trim();
  });
}

describe('history run with pending items', () => {
  beforeEach(() => {
    resetFakeStreams();
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('draws the cards from GET /runs/{id} before the replay and keeps them after it', async () => {
    vi.mocked(getRun).mockResolvedValue(pausedRun([LEFT]));
    open();
    await vi.waitFor(() => expect(cardTitles()).toEqual([LEFT_HEADING]));

    replay([DONE_ELSEWHERE, LEFT]);
    await flush();
    expect(cardTitles()).toEqual([LEFT_HEADING]);
    // 对话型：卡片接在这一轮的回答后面
    const turn = document.querySelector('.chat-turn');
    const list = document.querySelector('.pending-list');
    expect(turn?.compareDocumentPosition(list as Node)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  });

  it('drops the replayed items the server no longer has', async () => {
    let settle: (run: RunOut) => void = () => undefined;
    vi.mocked(getRun).mockReturnValue(
      new Promise((resolve) => {
        settle = resolve;
      }),
    );
    open('task');
    replay([DONE_ELSEWHERE, LEFT]);
    await flush();
    expect(cardTitles()).toEqual([DONE_HEADING, LEFT_HEADING]);

    settle(pausedRun([LEFT]));
    await vi.waitFor(() => expect(cardTitles()).toEqual([LEFT_HEADING]));
    // 任务型：卡片在结果区上方
    const list = document.querySelector('.pending-list');
    const result = document.querySelector('.task-result');
    expect(list?.compareDocumentPosition(result as Node)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  });

  it('syncs again after reconnecting and keeps out what was handled here', async () => {
    const review = humanInputItem('h1', { title: '复核' });
    vi.mocked(getRun).mockResolvedValue(pausedRun([LEFT, review]));
    vi.mocked(submitConfirmations).mockResolvedValue({ pending: [review] });
    open();
    replay([DONE_ELSEWHERE, LEFT, review]);
    await vi.waitFor(() => expect(cardTitles()).toEqual([LEFT_HEADING, '复核']));

    findByText(t('agentRuns.pending.approve'))?.click();
    await vi.waitFor(() => expect(cardTitles()).toEqual(['复核']));

    lastStream().fail(Response.json({ title: '断了', status: 503 }, { status: 503 }));
    await vi.waitFor(() => expect(findByText(t('agentRuns.debug.reconnect'))).toBeDefined());
    vi.mocked(getRun).mockResolvedValue(pausedRun([review]));
    findByText(t('agentRuns.debug.reconnect'))?.click();
    expect(openedStreams()).toHaveLength(2);
    // 重放把三项都带回来：在这里处理掉的 c2、上次按接口去掉的 c1 都不再出现
    replay([DONE_ELSEWHERE, LEFT, review]);
    await vi.waitFor(() => expect(cardTitles()).toEqual(['复核']));
    expect(getRun).toHaveBeenCalledTimes(2);
  });
});
