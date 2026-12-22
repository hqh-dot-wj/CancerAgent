import { type ProblemDetail, ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { defineComponent, h, ref } from 'vue';
import { resolveUserNames } from '@/api/directory';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import {
  type EvalCaseOut,
  type EvalMetricsOut,
  type EvalRunBriefOut,
  type EvalRunOut,
  getEvalRun,
  listEvalCases,
  listEvalRuns,
  listMissedQueries,
  submitEvalRun,
} from '@/api/knowledgeRetrieval';
import type { CursorPage } from '@/composables/useCursorList';
import { resetUserNames } from '@/composables/useUserNames';
import { findByText, flush, mount, probeTableColumns, typeInto, unmountAll } from '@/testing';
import { type KnowledgeTab, provideActiveTab } from '../tabs';
import EvalTab from './EvalTab.vue';

vi.mock('@/api/knowledgeRetrieval', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeRetrieval')>()),
  listEvalRuns: vi.fn(),
  getEvalRun: vi.fn(),
  submitEvalRun: vi.fn(),
  listEvalCases: vi.fn(),
  listMissedQueries: vi.fn(),
  hitTest: vi.fn(),
}));

vi.mock('@/api/directory', async (original) => ({
  ...(await original<typeof import('@/api/directory')>()),
  resolveUserNames: vi.fn(),
}));

function kb(actions: string[]): KnowledgeBaseOut {
  return {
    id: 'kb1',
    name: '制度',
    status: 'active',
    my_actions: actions,
    retrieval_defaults: { top_n: 5, rewrite_query: false },
  } as KnowledgeBaseOut;
}

const VIEWER = kb(['view', 'use']);
const EDITOR = kb(['view', 'use', 'edit']);

function page<T>(items: T[]): CursorPage<T> {
  return { items, next_cursor: null, has_more: false, total: items.length, total_capped: false };
}

function metrics(recall: number, mrr: number, vector = 0.25): EvalMetricsOut {
  return {
    space_id: 1,
    case_count: 20,
    evaluated_count: 18,
    recall_at_5: recall,
    mrr,
    vector_recall_at_5: vector,
  };
}

function run(id: string, extra: Partial<EvalRunBriefOut> = {}): EvalRunBriefOut {
  return {
    id,
    status: 'succeeded',
    attempts: 1,
    error_code: null,
    metrics: metrics(0.8333, 0.5),
    options: null,
    requested_by: 'u-me',
    created_at: '2026-12-20T08:00:00Z',
    started_at: '2026-12-20T08:00:00Z',
    finished_at: '2026-12-20T08:00:12.300Z',
    ...extra,
  };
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

function mountTab(base: KnowledgeBaseOut) {
  const tab = ref<KnowledgeTab | undefined>('eval');
  const Host = defineComponent({
    setup() {
      provideActiveTab(tab);
      return () => h(EvalTab, { kb: base });
    },
  });
  return mount(Host, {});
}

function texts(selector: string, scope: ParentNode = document): string[] {
  return [...scope.querySelectorAll(selector)].map(
    (el) => el.textContent?.replace(/\s+/g, ' ').trim() ?? '',
  );
}

function runRows(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>('.eval-run-table .el-table__body tr')];
}

function dialog(): HTMLElement {
  return document.querySelector('.el-dialog') as HTMLElement;
}

describe('EvalTab runs, second step', () => {
  beforeEach(() => {
    resetUserNames();
    vi.mocked(resolveUserNames)
      .mockReset()
      .mockResolvedValue([{ id: 'u2', display_name: '王五', username: 'wang', status: 'active' }]);
    vi.mocked(listEvalRuns).mockReset().mockResolvedValue(page([]));
    vi.mocked(getEvalRun).mockReset();
    vi.mocked(submitEvalRun).mockReset();
    vi.mocked(listEvalCases)
      .mockReset()
      .mockResolvedValue(page([evalCase('case1', '年假有几天'), evalCase('case2', '病假')]));
    vi.mocked(listMissedQueries).mockReset().mockResolvedValue(page([]));
  });

  afterEach(unmountAll);

  it('compares the latest successful run with the one before it', async () => {
    vi.mocked(listEvalRuns).mockResolvedValue(
      page([
        run('r3'),
        run('r2', { status: 'failed', metrics: null, error_code: 'EVAL_FAILED' }),
        run('r1', { metrics: metrics(0.8, 0.53) }),
      ]),
    );
    mountTab(VIEWER);
    await flush();
    expect(texts('.eval-readouts__delta')).toEqual(['较上次 +3.3%', '较上次 -0.030', '较上次 0%']);
    unmountAll();

    vi.mocked(listEvalRuns).mockResolvedValue(page([run('r1')]));
    mountTab(VIEWER);
    await flush();
    expect(document.querySelector('.eval-readouts__value')).not.toBeNull();
    expect(document.querySelector('.eval-readouts__delta')).toBeNull();
  });

  it('draws Recall@5 and MRR over the successful runs, only once there are two', async () => {
    vi.mocked(listEvalRuns).mockResolvedValue(
      page([run('r3'), run('r2', { status: 'failed', metrics: null }), run('r1')]),
    );
    mountTab(VIEWER);
    await flush();
    const chart = document.querySelector('.eval-trend') as HTMLElement;
    expect(texts('.trend-chart__legend li', chart)).toEqual(['Recall@5', 'MRR']);
    expect(chart.querySelectorAll('.trend-chart__line')).toHaveLength(2);
    expect(chart.querySelectorAll('.trend-chart__point')).toHaveLength(4);
    unmountAll();

    vi.mocked(listEvalRuns).mockResolvedValue(page([run('r1')]));
    mountTab(VIEWER);
    await flush();
    expect(document.querySelector('.eval-trend')).toBeNull();
  });

  it('lists vector recall, space, duration, custom parameters and who asked', async () => {
    vi.mocked(listEvalRuns).mockResolvedValue(
      page([
        run('r2', {
          requested_by: 'u2',
          options: { rerank: false, top_n: 3 },
          finished_at: '2026-12-20T08:02:05Z',
        }),
        run('r1'),
      ]),
    );
    mountTab(VIEWER);
    await flush();
    expect(texts('.eval-run-table .el-table__header th')).toEqual([
      '时间',
      '状态',
      'Recall@5',
      'MRR',
      '向量路 Recall@5',
      '空间',
      '耗时',
      '提交人',
    ]);
    const [custom, plain] = runRows();
    expect(custom?.textContent).toContain('自定义参数');
    expect(custom?.textContent).toContain('25%');
    expect(custom?.textContent).toContain('#1');
    expect(custom?.textContent).toContain('2 分 5 秒');
    await vi.waitFor(() => expect(custom?.textContent).toContain('王五'));
    expect(plain?.textContent).not.toContain('自定义参数');
    expect(plain?.textContent).toContain('12.3 秒');
    expect(plain?.textContent).toContain('我');
    expect(resolveUserNames).toHaveBeenCalledWith(['u2']);

    custom?.querySelector('.el-tag')?.dispatchEvent(new MouseEvent('mouseenter'));
    await vi.waitFor(() => expect(texts('.el-popper')).toContain('重排 关；返回条数 3'));
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('runs with custom parameters from a dialog, for editors only', async () => {
    mountTab(VIEWER);
    await flush();
    expect(findByText('带参数运行')).toBeUndefined();
    unmountAll();

    vi.mocked(submitEvalRun)
      .mockRejectedValueOnce(
        new ProblemDetailError({
          type: 'about:blank',
          title: '',
          status: 409,
          code: 'EVAL_RUN_ACTIVE',
        } as ProblemDetail),
      )
      .mockResolvedValueOnce({ ...run('r9'), status: 'queued', report: null } as EvalRunOut);
    mountTab(EDITOR);
    await flush();
    findByText('带参数运行')?.click();
    await vi.waitFor(() => expect(dialog()).not.toBeNull());
    const topN = dialog().querySelector<HTMLInputElement>('input[name="top_n"]')!;
    typeInto(topN, '3');
    topN.dispatchEvent(new Event('change', { bubbles: true }));
    await flush();

    findByText('运行评测', 'button', dialog())?.click();
    await flush();
    expect(submitEvalRun).toHaveBeenLastCalledWith('kb1', { rerank: true, top_n: 3 });
    expect(document.querySelector('.el-message')?.textContent).toContain('已有未结束的评测');
    expect(dialog().closest('.el-overlay')?.getAttribute('style') ?? '').not.toContain('none');

    findByText('运行评测', 'button', dialog())?.click();
    await vi.waitFor(() => expect(submitEvalRun).toHaveBeenCalledTimes(2));
    await vi.waitFor(() =>
      expect(dialog().closest('.el-overlay')?.getAttribute('style')).toContain('none'),
    );
  });

  it('shows reciprocal rank and vector recall per case, and lists stale cases last', async () => {
    const done = run('r1', { options: { rerank: true, top_n: 3 } });
    vi.mocked(listEvalRuns).mockResolvedValue(page([done]));
    vi.mocked(getEvalRun).mockResolvedValue({
      ...done,
      report: {
        ...metrics(0.5, 0.5),
        ran_at: '2026-12-20T08:01:00Z',
        ran_by: 'u-me',
        stale_case_ids: ['case2'],
        per_case: [
          {
            case_id: 'case1',
            recall_at_5: 0.5,
            reciprocal_rank: 0.333,
            vector_recall_at_5: 1,
            first_hit_rank: 3,
            retrieved_paragraph_ids: ['p9', 'p1'],
            errors: [],
          },
        ],
      },
    });
    mountTab(VIEWER);
    await flush();
    runRows()[0]?.click();
    const drawer = await vi.waitFor(() => {
      const found = document.querySelector('.el-drawer') as HTMLElement;
      expect(found.querySelectorAll('.el-table__body tr')).toHaveLength(2);
      return found;
    });
    expect(texts('.el-table__header th', drawer)).toEqual([
      '问题',
      'Recall@5',
      '倒数排名',
      '首个命中名次',
      '向量路召回',
      '错误',
    ]);
    const [first, stale] = [...drawer.querySelectorAll('.el-table__body tr')].map((tr) =>
      [...tr.querySelectorAll('td')].map((td) => td.textContent?.trim()),
    );
    expect(first).toEqual(['年假有几天', '50%', '0.333', '3', '100%', '']);
    expect(stale?.[0]).toBe('病假已失效');
    expect(stale?.slice(1, -1)).toEqual(['—', '—', '—', '—']);
    expect(texts('.eval-run-drawer__options .el-tag', drawer)).toEqual(['返回条数 3']);
    expect(probeTableColumns().failures).toEqual([]);
  });
});
