import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getRun, listDebugRuns, listRunSteps } from '@/api/agentRuns';
import { i18n } from '@/plugins/i18n';
import { findByText, flush, mount, probeTableColumns, unmountAll } from '@/testing';
import { fakeDraftEditor, provideFakeEditor, sampleGraph } from '@/testing/draftEditor';
import DebugPanel from './DebugPanel.vue';
import { lastStream, openedStreams, resetFakeStreams } from './testing/fakeRunStream';
import { agentOf, listItem, pageOf, runOut, SAMPLE_ELAPSED_MS, stepOut } from './testing/fixtures';

vi.mock('@/api/agentRuns', async (original) => ({
  ...(await original<typeof import('@/api/agentRuns')>()),
  listDebugRuns: vi.fn(),
  getRun: vi.fn(),
  listRunSteps: vi.fn(),
}));

vi.mock('@agent-platform/chat-ui', async (original) =>
  (await import('./testing/fakeRunStream')).withFakeStream(await original()),
);

const t = i18n.global.t;
const POLL_MS = 3000;
const ITEMS = [
  listItem({ id: 'r3', status: 'running', elapsed_ms: null, usage: undefined }),
  listItem({ id: 'r2', mode: 'single_node', node_id: 'agent', status: 'failed' }),
  listItem({ id: 'r1', mode: 'from_node', node_id: 'answer', base_run_id: 'r0' }),
];

async function openHistory(kind: 'chat' | 'task' = 'chat') {
  const editor = fakeDraftEditor({ graph: sampleGraph(kind) });
  mount(DebugPanel, { agent: agentOf(kind) }, {}, { provide: [provideFakeEditor(editor)] });
  await flush();
  findByText(t('agentRuns.debug.history'))?.click();
  await flush();
  await vi.waitFor(() => expect(listDebugRuns).toHaveBeenCalled());
  await flush();
}

function rows(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>('.run-history .el-table__body .el-table__row')];
}

function cells(row: HTMLElement): string[] {
  return [...row.querySelectorAll('td')].map((cell) => cell.textContent.trim());
}

describe('run history', () => {
  beforeEach(() => {
    resetFakeStreams();
    vi.mocked(listDebugRuns).mockResolvedValue(pageOf(ITEMS));
    vi.mocked(getRun).mockResolvedValue(runOut({ id: 'r2', inputs: { query: '退货怎么办理？' } }));
    vi.mocked(listRunSteps).mockResolvedValue([stepOut()]);
  });

  afterEach(() => {
    unmountAll();
    vi.useRealTimers();
    vi.clearAllMocks();
  });

  it('lists my debug runs with the time, mode, status and elapsed time', async () => {
    await openHistory();

    expect(listDebugRuns).toHaveBeenCalledWith('a1', { cursor: undefined });
    const [running, single, fromNode] = rows().map(cells);
    expect(running?.slice(1)).toEqual(['完整', t('agentRuns.status.running'), '—']);
    expect(single?.slice(1)).toEqual(['单节点「智能体」', t('agentRuns.status.failed'), '3.2 秒']);
    expect(fromNode?.[1]).toBe('从「回复」开始');
    expect(document.body.textContent).toContain('共 3 条');
  });

  it('renders every column without throwing on partial rows', async () => {
    await openHistory();
    const probe = probeTableColumns();
    expect(probe.failures).toEqual([]);
    expect(probe.probed).toBe(4);
  });

  it('says so when there is no run yet', async () => {
    vi.mocked(listDebugRuns).mockResolvedValue(pageOf([]));
    await openHistory();
    expect(document.body.textContent).toContain(t('agentRuns.history.empty'));
  });

  it('subscribes again to a run that is clicked and shows its answer', async () => {
    await openHistory();
    rows()[1]?.click();
    await flush();

    expect(lastStream().url).toBe('/api/admin/v1/runs/r2/events');
    expect(getRun).toHaveBeenCalledWith('r2', expect.any(AbortSignal));
    await vi.waitFor(() =>
      expect(document.querySelector('.chat-turn__query')?.textContent).toBe('退货怎么办理？'),
    );
    // 单节点试跑：写上方式
    expect(document.querySelector('.chat-turn__note')?.textContent).toBe('单节点「智能体」');
    // 流已过期：后端补一条合成的终止事件
    lastStream().push('run.end', {
      status: 'succeeded',
      answer: '七天内可以退货',
      elapsed_ms: SAMPLE_ELAPSED_MS,
    });
    await vi.waitFor(() =>
      expect(document.querySelector('.answer-markdown')?.textContent.trim()).toBe('七天内可以退货'),
    );
    expect(document.querySelector('.run-summary')?.textContent).toContain('耗时 3.2 秒');

    findByText(t('agentRuns.debug.detail'))?.click();
    await flush();
    expect(listRunSteps).toHaveBeenCalledWith('r2', expect.any(AbortSignal));

    findByText(t('agentRuns.history.back'))?.click();
    await flush();
    expect(rows()).toHaveLength(ITEMS.length);

    // 还在跑的那次：离开时关掉它的流
    rows()[0]?.click();
    await flush();
    expect(lastStream().url).toBe('/api/admin/v1/runs/r3/events');
    findByText(t('agentRuns.history.back'))?.click();
    await flush();
    expect(openedStreams().map((stream) => stream.ended)).toEqual(['terminal', 'closed']);
  });

  it('shows the outputs of a task run', async () => {
    vi.mocked(getRun).mockResolvedValue(runOut({ id: 'r3', kind: 'task' }));
    await openHistory('task');
    rows()[0]?.click();
    await flush();
    lastStream().push('run.end', { status: 'succeeded', outputs: { text: '摘要' }, elapsed_ms: 1 });
    await vi.waitFor(() =>
      expect(document.querySelector('.task-result__value')?.textContent).toBe('摘要'),
    );
    expect(document.querySelector('.chat-turn')).toBeNull();
  });

  it('keeps refreshing while a run in the list has not ended', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    await openHistory();
    expect(listDebugRuns).toHaveBeenCalledTimes(1);

    vi.mocked(listDebugRuns).mockResolvedValue(
      pageOf(ITEMS.map((item) => ({ ...item, status: 'succeeded' as const }))),
    );
    vi.advanceTimersByTime(POLL_MS);
    await flush();
    expect(listDebugRuns).toHaveBeenCalledTimes(2);
    expect(cells(rows()[0] as HTMLElement)[2]).toBe(t('agentRuns.status.succeeded'));

    vi.advanceTimersByTime(POLL_MS);
    await flush();
    expect(listDebugRuns).toHaveBeenCalledTimes(2);
  });
});
