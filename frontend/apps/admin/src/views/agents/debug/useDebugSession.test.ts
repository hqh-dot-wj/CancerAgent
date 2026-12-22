import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { effectScope, type EffectScope } from 'vue';
import { cancelRun, createDebugRun, getRun } from '@/api/agentRuns';
import { bindAuthStatusHandlers } from '@/api/client';
import { i18n } from '@/plugins/i18n';
import { type FakeDraftEditor, fakeDraftEditor, sampleDraftMeta } from '@/testing/draftEditor';
import type { Issue } from '@/workflow/dsl/types';
import { lastStream, openedStreams, resetFakeStreams } from './testing/fakeRunStream';
import { field, graphWith, problem, runOut } from './testing/fixtures';
import { confirmationItem, pauseEvents } from './testing/pending';
import { useDebugSession } from './useDebugSession';

vi.mock('@/api/agentRuns', async (original) => ({
  ...(await original<typeof import('@/api/agentRuns')>()),
  createDebugRun: vi.fn(),
  cancelRun: vi.fn(),
  getRun: vi.fn(),
}));

vi.mock('@agent-platform/chat-ui', async (original) =>
  (await import('./testing/fakeRunStream')).withFakeStream(await original()),
);

const ISSUE: Issue = {
  code: 'MODEL_NOT_USABLE',
  level: 'error',
  message: '没有这个模型的使用权',
  node_id: 'agent',
  path: '/config/model',
};

const TOPIC = field('topic', 'string', { label: '主题', required: true });
const t = i18n.global.t;

let scope: EffectScope | undefined;

function setup(editor: FakeDraftEditor = fakeDraftEditor({ graph: graphWith('task', [TOPIC]) })) {
  scope = effectScope();
  const session = scope.run(() => useDebugSession('a1', editor));
  if (!session) {
    throw new Error('useDebugSession 没有返回会话');
  }
  return { session, editor };
}

function messageText(): string {
  return document.querySelector('.el-message')?.textContent ?? '';
}

describe('debug session', () => {
  beforeEach(() => {
    resetFakeStreams();
    vi.mocked(createDebugRun).mockResolvedValue({ run_id: 'r1', debug_session_id: 's1' });
    vi.mocked(cancelRun).mockResolvedValue(undefined);
    vi.mocked(getRun).mockResolvedValue(runOut());
  });

  afterEach(() => {
    scope?.stop();
    vi.clearAllMocks();
    bindAuthStatusHandlers(undefined);
    document.body.innerHTML = '';
  });

  it('flushes, starts with the saved revision and follows the events of the run', async () => {
    const { session, editor } = setup();
    editor.meta.value = sampleDraftMeta({ revision: 7 });
    const flush = vi.spyOn(editor, 'flush');

    await expect(session.start({ topic: '年假' })).resolves.toBe(true);

    expect(flush).toHaveBeenCalledTimes(1);
    expect(createDebugRun).toHaveBeenCalledWith('a1', {
      draft_revision: 7,
      debug_session_id: null,
      inputs: { topic: '年假' },
      mode: 'full',
    });
    expect(lastStream().url).toBe('/api/admin/v1/runs/r1/events');
    expect(lastStream().options.headers).toEqual({ 'X-Requested-With': 'fetch' });
    expect(session.running).toBe(true);

    lastStream().push('run.start', { run_id: 'r1', agent_id: 'a1', kind: 'task', debug: true });
    expect(session.turns[0]?.state.status).toBe('running');
    lastStream().push('run.end', {
      status: 'succeeded',
      outputs: { text: '结果' },
      elapsed_ms: 900,
    });

    expect(session.running).toBe(false);
    expect(session.turns[0]?.state.outputs).toEqual({ text: '结果' });
  });

  it('keeps the debug session for the next turn and drops it for a new session', async () => {
    const { session } = setup();
    await session.start({ topic: '一' });
    lastStream().push('run.end', { status: 'succeeded', elapsed_ms: 1 });
    vi.mocked(createDebugRun).mockResolvedValue({ run_id: 'r2', debug_session_id: 's1' });
    await session.start({ topic: '二' });

    expect(vi.mocked(createDebugRun).mock.calls[1]?.[1].debug_session_id).toBe('s1');
    expect(session.turns.map((turn) => turn.runId)).toEqual(['r1', 'r2']);
    // 上一轮停在它结束时的状态
    expect(session.turns[0]?.state.status).toBe('succeeded');

    session.reset();
    expect(session.turns).toEqual([]);
    expect(openedStreams()[1]?.ended).toBe('closed');
    await session.start({ topic: '三' });
    expect(vi.mocked(createDebugRun).mock.calls[2]?.[1].debug_session_id).toBeNull();
  });

  it('flushes again and resends once on 412, and reports a conflict when it is still stale', async () => {
    const { session, editor } = setup();
    const flush = vi.spyOn(editor, 'flush');
    const conflict = vi.spyOn(editor, 'reportConflict');
    vi.mocked(createDebugRun).mockRejectedValueOnce(problem(412, 'ETAG_MISMATCH'));

    await expect(session.start({ topic: '年假' })).resolves.toBe(true);
    expect(flush).toHaveBeenCalledTimes(2);
    expect(conflict).not.toHaveBeenCalled();
    lastStream().push('run.end', { status: 'succeeded', elapsed_ms: 1 });

    vi.mocked(createDebugRun)
      .mockRejectedValueOnce(problem(412, 'ETAG_MISMATCH'))
      .mockRejectedValueOnce(problem(412, 'ETAG_MISMATCH'));
    await expect(session.start({ topic: '年假' })).resolves.toBe(false);
    expect(createDebugRun).toHaveBeenCalledTimes(4);
    expect(conflict).toHaveBeenCalledTimes(1);
    expect(messageText()).toBe('');
  });

  it('opens the issue list with the issues of GRAPH_INVALID', async () => {
    const { session, editor } = setup();
    vi.mocked(createDebugRun).mockRejectedValueOnce(
      problem(400, 'GRAPH_INVALID', undefined, { issues: [ISSUE] }),
    );

    await expect(session.start({ topic: '年假' })).resolves.toBe(false);
    expect(editor.issues.value).toEqual([ISSUE]);
    expect(editor.issueListOpen.value).toBe(true);
    expect(session.turns).toEqual([]);
  });

  it('points RUN_INPUT_INVALID at the field the server names', async () => {
    const { session } = setup();
    vi.mocked(createDebugRun)
      .mockRejectedValueOnce(
        problem(400, 'RUN_INPUT_INVALID', '缺少必填输入：主题', { field: 'topic' }),
      )
      .mockRejectedValueOnce(problem(400, 'RUN_INPUT_INVALID', '未声明的输入：extra'));

    await session.start({});
    expect(session.inputProblem).toEqual({ field: 'topic', message: '缺少必填输入：主题' });
    session.clearInputProblem();
    expect(session.inputProblem).toBeNull();

    await session.start({ topic: '年假', extra: 1 });
    expect(session.inputProblem).toEqual({ field: null, message: '未声明的输入：extra' });
  });

  it('tests a node and runs from a node in the same session', async () => {
    const { session, editor } = setup();
    editor.meta.value = sampleDraftMeta({ revision: 3 });
    await session.start({ topic: '一' });
    lastStream().push('run.end', { status: 'succeeded', elapsed_ms: 1 });
    expect(session.lastEnded?.runId).toBe('r1');
    expect(session.baseRun?.runId).toBe('r1');

    vi.mocked(createDebugRun).mockResolvedValue({ run_id: 'r2', debug_session_id: 's1' });
    const nodeInputs = { 'start.topic': '二' };
    await expect(
      session.launch({ mode: 'single_node', nodeId: 'agent', nodeInputs }),
    ).resolves.toEqual({ status: 'started', runId: 'r2' });
    expect(vi.mocked(createDebugRun).mock.calls[1]?.[1]).toEqual({
      draft_revision: 3,
      debug_session_id: 's1',
      mode: 'single_node',
      node_id: 'agent',
      node_inputs: nodeInputs,
    });
    // 同一时间只有一次
    await expect(
      session.launch({ mode: 'from_node', nodeId: 'agent', baseRunId: 'r1' }),
    ).resolves.toEqual({ status: 'busy' });
    lastStream().push('run.end', { status: 'succeeded', elapsed_ms: 1 });
    // 单节点试跑的变量池能先填，但上游都没有结果，不能作基准
    expect(session.lastEnded?.runId).toBe('r2');
    expect(session.baseRun?.runId).toBe('r1');

    vi.mocked(createDebugRun).mockResolvedValue({ run_id: 'r3', debug_session_id: 's1' });
    await session.launch({ mode: 'from_node', nodeId: 'agent', baseRunId: 'r1' });
    expect(vi.mocked(createDebugRun).mock.calls[2]?.[1]).toEqual({
      draft_revision: 3,
      mode: 'from_node',
      node_id: 'agent',
      base_run_id: 'r1',
    });
    lastStream().push('run.error', {
      status: 'interrupted',
      code: 'INTERRUPTED',
      message: 'heartbeat lost',
      retryable: true,
    });
    // 被标为中断的没有变量池
    expect(session.lastEnded?.runId).toBe('r2');

    // 重试按原来的方式再发，换掉最后一次
    vi.mocked(createDebugRun).mockResolvedValue({ run_id: 'r4', debug_session_id: 's1' });
    await expect(session.retry()).resolves.toBe(true);
    expect(vi.mocked(createDebugRun).mock.calls[3]?.[1]).toMatchObject({
      mode: 'from_node',
      base_run_id: 'r1',
    });
    expect(session.turns.map((turn) => turn.runId)).toEqual(['r1', 'r2', 'r4']);
  });

  it('hands the errors of a canvas launch back without marking the start inputs', async () => {
    const { session } = setup();
    const error = problem(400, 'RUN_INPUT_INVALID', '应为文本', { field: 'start.topic' });
    vi.mocked(createDebugRun).mockRejectedValueOnce(error);

    await expect(
      session.launch({ mode: 'single_node', nodeId: 'agent', nodeInputs: { 'start.topic': 1 } }),
    ).resolves.toEqual({ status: 'failed', error });
    expect(session.inputProblem).toBeNull();
    expect(messageText()).toBe('');
  });

  it('shows the error code text when too many debug runs are going on', async () => {
    const { session } = setup();
    vi.mocked(createDebugRun).mockRejectedValueOnce(
      problem(429, 'DEBUG_RUN_LIMIT', '每人最多同时进行 3 个调试运行'),
    );

    await expect(session.start({ topic: '年假' })).resolves.toBe(false);
    await vi.waitFor(() => expect(messageText()).toContain(t('errors.DEBUG_RUN_LIMIT')));
  });

  it('does not start when the draft could not be saved', async () => {
    const { session, editor } = setup();
    vi.spyOn(editor, 'flush').mockResolvedValue(false);

    await expect(session.start({ topic: '年假' })).resolves.toBe(false);
    expect(createDebugRun).not.toHaveBeenCalled();
    await vi.waitFor(() => expect(messageText()).toContain(t('agentRuns.debug.notSaved')));
  });

  it('stops a run and waits for run.end', async () => {
    const { session } = setup();
    await session.start({ topic: '年假' });
    lastStream().push('run.start', { run_id: 'r1', agent_id: 'a1', kind: 'task', debug: true });

    await session.stop();
    expect(cancelRun).toHaveBeenCalledWith('r1');
    expect(session.stopping).toBe(true);
    expect(session.running).toBe(true);

    lastStream().push('run.end', { status: 'cancelled', elapsed_ms: 400 });
    expect(session.running).toBe(false);
    await vi.waitFor(() => expect(session.stopping).toBe(false));
    expect(session.turns[0]?.state.status).toBe('cancelled');
  });

  it('ignores RUN_ALREADY_ENDED when stopping', async () => {
    const { session } = setup();
    await session.start({ topic: '年假' });
    vi.mocked(cancelRun).mockRejectedValueOnce(problem(409, 'RUN_ALREADY_ENDED'));

    await session.stop();
    expect(session.stopping).toBe(false);
    expect(messageText()).toBe('');
  });

  it('retries the last turn with the same inputs in the same session', async () => {
    const { session } = setup();
    await session.start({ topic: '年假' });
    lastStream().push('run.error', {
      status: 'failed',
      code: 'MODEL_UNAVAILABLE',
      message: '候选模型都不可用',
      retryable: true,
    });
    vi.mocked(createDebugRun).mockResolvedValue({ run_id: 'r2', debug_session_id: 's1' });

    await expect(session.retry()).resolves.toBe(true);
    expect(vi.mocked(createDebugRun).mock.calls[1]?.[1]).toMatchObject({
      inputs: { topic: '年假' },
      debug_session_id: 's1',
    });
    expect(session.turns.map((turn) => turn.runId)).toEqual(['r2']);
  });

  it('explains a stream that cannot be opened and reconnects on request', async () => {
    const onUnauthorized = vi.fn();
    bindAuthStatusHandlers({ onUnauthorized, onForbidden: vi.fn() });
    const { session } = setup();
    await session.start({ topic: '年假' });

    const body = { title: '运行不存在', status: 404, code: 'RUN_NOT_FOUND' };
    lastStream().fail(Response.json(body, { status: 404 }));
    await vi.waitFor(() => expect(session.failure).toBe(t('errors.RUN_NOT_FOUND')));
    expect(session.running).toBe(false);

    session.reconnect();
    expect(openedStreams()).toHaveLength(2);
    expect(session.failure).toBe('');
    lastStream().fail(Response.json({ title: '请先登录', status: 401 }, { status: 401 }));
    await vi.waitFor(() => expect(onUnauthorized).toHaveBeenCalledTimes(1));
  });

  it('drops the pending items handled elsewhere after reconnecting', async () => {
    const { session } = setup();
    await session.start({ topic: '年假' });
    const handled = confirmationItem('c1');
    const left = confirmationItem('c2');
    // 从头重放：开始，再停在两项上
    const replay = (): void => {
      lastStream().push('run.start', { run_id: 'r1', agent_id: 'a1', kind: 'task', debug: true });
      for (const [type, data] of pauseEvents([handled, left])) {
        lastStream().push(type, data);
      }
    };
    replay();
    expect(session.turns[0]?.state.pending.map((item) => item.item_id)).toEqual(['c1', 'c2']);

    lastStream().fail(Response.json({ title: '断了', status: 503 }, { status: 503 }));
    await vi.waitFor(() => expect(session.failure).not.toBe(''));
    vi.mocked(getRun).mockResolvedValue(runOut({ status: 'paused', pending: [left] }));
    session.reconnect();
    replay();
    await vi.waitFor(() =>
      expect(session.turns[0]?.state.pending.map((item) => item.item_id)).toEqual(['c2']),
    );
    expect(getRun).toHaveBeenCalledWith('r1');
    expect(session.turns[0]?.state.status).toBe('paused');
  });
});
