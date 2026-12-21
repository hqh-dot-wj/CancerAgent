import { type ProblemDetail, ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { defineComponent, h, ref } from 'vue';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import {
  type CaseResultOut,
  type EvalCaseOut,
  type EvalRunBriefOut,
  type EvalRunOut,
  getEvalRun,
  listEvalCases,
  listEvalRuns,
  listMissedQueries,
  submitEvalRun,
} from '@/api/knowledgeRetrieval';
import type { CursorPage } from '@/composables/useCursorList';
import { findByText, flush, mount, probeTableColumns, unmountAll } from '@/testing';
import { type KnowledgeTab, provideActiveTab } from '../tabs';
import EvalTab from './EvalTab.vue';
import { POLL_MS } from './useEvalRuns';

vi.mock('@/api/knowledgeRetrieval', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeRetrieval')>()),
  listEvalRuns: vi.fn(),
  getEvalRun: vi.fn(),
  submitEvalRun: vi.fn(),
  listEvalCases: vi.fn(),
  listMissedQueries: vi.fn(),
  hitTest: vi.fn(),
}));

function kb(actions: string[]): KnowledgeBaseOut {
  return { id: 'kb1', name: '制度', status: 'active', my_actions: actions } as KnowledgeBaseOut;
}

const VIEWER = kb(['view', 'use']);
const EDITOR = kb(['view', 'use', 'edit']);

function page<T>(items: T[], total = items.length): CursorPage<T> {
  return { items, next_cursor: null, has_more: false, total, total_capped: false };
}

const METRICS = {
  space_id: 1,
  case_count: 20,
  evaluated_count: 18,
  recall_at_5: 0.8333,
  mrr: 0.5,
  vector_recall_at_5: 0.25,
};

function run(
  id: string,
  status: EvalRunBriefOut['status'],
  extra: Partial<EvalRunBriefOut> = {},
): EvalRunBriefOut {
  const done = status === 'succeeded';
  return {
    id,
    status,
    attempts: 1,
    error_code: null,
    metrics: done ? METRICS : null,
    requested_by: 'u-me',
    created_at: '2026-12-20T08:00:00Z',
    started_at: null,
    finished_at: done ? '2026-12-20T08:01:00Z' : null,
    ...extra,
  };
}

function detail(brief: EvalRunBriefOut, perCase: CaseResultOut[] = []): EvalRunOut {
  const report =
    brief.status === 'succeeded'
      ? {
          ...METRICS,
          stale_case_ids: [],
          per_case: perCase,
          ran_at: '2026-12-20T08:01:00Z',
          ran_by: 'u-me',
        }
      : null;
  return { ...brief, options: null, report };
}

function evalCase(id: string, question: string): EvalCaseOut {
  return {
    id,
    question,
    expected_paragraph_ids: ['p1'],
    stale_paragraph_ids: [],
    created_by: 'u-me',
    created_at: '2026-12-19T08:00:00Z',
    updated_at: '2026-12-19T08:00:00Z',
  };
}

function problem(code: string): ProblemDetailError {
  const body: ProblemDetail = { type: 'about:blank', title: code, status: 409, code };
  return new ProblemDetailError(body);
}

/** 挂在详情页里：provide 当前页签，切页签时轮询要停 */
function mountTab(base: KnowledgeBaseOut) {
  const tab = ref<KnowledgeTab | undefined>('eval');
  const Host = defineComponent({
    setup() {
      provideActiveTab(tab);
      return () => h(EvalTab, { kb: base });
    },
  });
  return { ...mount(Host, {}), tab };
}

function runButton(): HTMLButtonElement | undefined {
  return findByText('运行评测') as HTMLButtonElement | undefined;
}

function message(): string {
  return [...document.querySelectorAll('.el-message')].map((el) => el.textContent).join(' ');
}

function headText(root: HTMLElement): string {
  return root.querySelector('.eval-runs__head')?.textContent ?? '';
}

function setVisibility(state: DocumentVisibilityState): void {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
  document.dispatchEvent(new Event('visibilitychange'));
}

describe('EvalTab runs', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    vi.mocked(listEvalRuns).mockReset();
    vi.mocked(listEvalRuns).mockResolvedValue(page([]));
    vi.mocked(getEvalRun).mockReset();
    vi.mocked(submitEvalRun).mockReset();
    vi.mocked(listEvalCases).mockReset();
    vi.mocked(listEvalCases).mockResolvedValue(page([evalCase('case1', '年假有几天')]));
    vi.mocked(listMissedQueries).mockReset();
    vi.mocked(listMissedQueries).mockResolvedValue(page([]));
  });

  afterEach(() => {
    unmountAll();
    vi.useRealTimers();
    setVisibility('visible');
  });

  it('shows the latest successful run as readouts, or a single line without one', async () => {
    vi.mocked(listEvalRuns).mockResolvedValueOnce(
      page([run('r2', 'failed', { error_code: 'EVAL_FAILED' }), run('r1', 'succeeded')]),
    );
    const { root } = mountTab(VIEWER);
    await flush();

    const readouts = root.querySelector('.eval-readouts')?.textContent ?? '';
    expect(readouts).toContain('Recall@5');
    expect(readouts).toContain('83.3%');
    expect(readouts).toContain('0.500');
    expect(readouts).toContain('向量路 Recall@5');
    expect(readouts).toContain('25%');
    expect(readouts).toContain('18 / 20');
    expect(root.textContent).toContain('评测出错');
    unmountAll();

    const empty = mountTab(VIEWER);
    await flush();
    expect(empty.root.textContent).toContain('暂无评测结果');
    expect(empty.root.querySelector('.eval-run-table')).toBeNull();
  });

  it('shows the run button only to editors and blocks it while a run is unfinished', async () => {
    mountTab(VIEWER);
    await flush();
    expect(runButton()).toBeUndefined();
    unmountAll();

    vi.mocked(listEvalCases).mockResolvedValue(page([]));
    mountTab(EDITOR);
    await flush();
    expect(runButton()?.disabled).toBe(true);
    unmountAll();

    vi.mocked(listEvalCases).mockResolvedValue(page([evalCase('case1', '年假有几天')]));
    vi.mocked(listEvalRuns).mockResolvedValue(page([run('r1', 'running')]));
    const { root } = mountTab(EDITOR);
    await flush();
    expect(runButton()?.disabled).toBe(true);
    expect(headText(root)).toContain('进行中');
  });

  it('submits a run and polls every 3 seconds until it finishes', async () => {
    const queued = run('r3', 'queued');
    vi.mocked(submitEvalRun).mockResolvedValue(detail(queued));
    const { root } = mountTab(EDITOR);
    await flush();
    expect(runButton()?.disabled).toBe(false);

    vi.mocked(listEvalRuns).mockResolvedValue(page([queued]));
    runButton()?.click();
    await flush();
    expect(submitEvalRun).toHaveBeenCalledWith('kb1');
    expect(runButton()?.disabled).toBe(true);
    expect(headText(root)).toContain('排队中');

    vi.mocked(getEvalRun).mockResolvedValueOnce(detail(run('r3', 'running')));
    await vi.advanceTimersByTimeAsync(POLL_MS);
    await flush();
    expect(getEvalRun).toHaveBeenCalledTimes(1);
    expect(headText(root)).toContain('进行中');

    const finished = run('r3', 'succeeded');
    vi.mocked(getEvalRun).mockResolvedValueOnce(detail(finished));
    vi.mocked(listEvalRuns).mockResolvedValue(page([finished]));
    await vi.advanceTimersByTimeAsync(POLL_MS);
    await flush();
    expect(getEvalRun).toHaveBeenCalledTimes(2);
    expect(root.querySelector('.eval-readouts')?.textContent).toContain('83.3%');
    expect(runButton()?.disabled).toBe(false);

    await vi.advanceTimersByTimeAsync(POLL_MS * 2);
    expect(getEvalRun).toHaveBeenCalledTimes(2);
  });

  it('pauses polling while the tab or the page is hidden', async () => {
    vi.mocked(listEvalRuns).mockResolvedValue(page([run('r1', 'running')]));
    vi.mocked(getEvalRun).mockResolvedValue(detail(run('r1', 'running')));
    const { tab } = mountTab(VIEWER);
    await flush();

    tab.value = 'documents';
    await flush();
    await vi.advanceTimersByTimeAsync(POLL_MS * 2);
    expect(getEvalRun).not.toHaveBeenCalled();

    tab.value = 'eval';
    await flush();
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(getEvalRun).toHaveBeenCalledTimes(1);

    setVisibility('hidden');
    await vi.advanceTimersByTimeAsync(POLL_MS * 2);
    expect(getEvalRun).toHaveBeenCalledTimes(1);
  });

  it('explains a submit that is turned down', async () => {
    const { root } = mountTab(EDITOR);
    await flush();

    vi.mocked(submitEvalRun).mockRejectedValueOnce(problem('EVAL_RUN_ACTIVE'));
    vi.mocked(listEvalRuns).mockResolvedValue(page([run('r9', 'running')]));
    runButton()?.click();
    await flush();
    expect(message()).toContain('已有未结束的评测');
    await vi.waitFor(() => expect(runButton()?.disabled).toBe(true));
    expect(headText(root)).toContain('进行中');
    unmountAll();

    vi.mocked(listEvalRuns).mockResolvedValue(page([]));
    mountTab(EDITOR);
    await flush();
    vi.mocked(submitEvalRun).mockRejectedValueOnce(problem('EVAL_CASES_EMPTY'));
    runButton()?.click();
    await flush();
    expect(message()).toContain('用例都已失效');
  });

  it('tells why a run failed when polling sees it end', async () => {
    vi.mocked(listEvalRuns).mockResolvedValue(page([run('r1', 'queued')]));
    const { root } = mountTab(VIEWER);
    await flush();

    const failed = run('r1', 'failed', { error_code: 'EVAL_CASES_EMPTY' });
    vi.mocked(getEvalRun).mockResolvedValueOnce(detail(failed));
    vi.mocked(listEvalRuns).mockResolvedValue(page([failed]));
    await vi.advanceTimersByTimeAsync(POLL_MS);
    await flush();

    expect(message()).toContain('用例都已失效');
    const row = root.querySelector('.eval-run-table .el-table__body tr')?.textContent ?? '';
    expect(row).toContain('失败');
    expect(row).toContain('用例都已失效');
    expect(row).toContain('我');
  });

  it('opens a run and matches each result to its question', async () => {
    const done = run('r1', 'succeeded');
    vi.mocked(listEvalRuns).mockResolvedValue(page([done]));
    vi.mocked(getEvalRun).mockResolvedValue(
      detail(done, [
        {
          case_id: 'case1',
          recall_at_5: 1,
          reciprocal_rank: 1,
          vector_recall_at_5: 1,
          first_hit_rank: 1,
          retrieved_paragraph_ids: ['p1'],
          errors: [],
        },
        {
          case_id: 'gone',
          recall_at_5: 0,
          reciprocal_rank: 0,
          vector_recall_at_5: 0,
          first_hit_rank: null,
          retrieved_paragraph_ids: [],
          errors: ['v:1:EMBED_FAILED'],
        },
      ]),
    );
    const { root } = mountTab(VIEWER);
    await flush();

    root.querySelector<HTMLElement>('.eval-run-table .el-table__body tr')?.click();
    await vi.waitFor(() =>
      expect(document.querySelectorAll('.el-drawer .el-table__body tr')).toHaveLength(2),
    );
    const rows = [...document.querySelectorAll('.el-drawer .el-table__body tr')].map(
      (tr) => tr.textContent ?? '',
    );
    expect(getEvalRun).toHaveBeenCalledWith('kb1', 'r1', expect.any(AbortSignal));
    expect(rows[0]).toContain('年假有几天');
    expect(rows[0]).toContain('100%');
    expect(rows[1]).toContain('用例已删除');
    expect(rows[1]).toContain('v:1:EMBED_FAILED');

    const probe = probeTableColumns();
    expect(probe.failures).toEqual([]);
    expect(probe.probed).toBeGreaterThan(0);
  });
});
