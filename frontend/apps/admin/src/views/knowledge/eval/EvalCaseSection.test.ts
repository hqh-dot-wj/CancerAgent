import { type ProblemDetail, ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { resolveUserNames } from '@/api/directory';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import {
  createEvalCase,
  deleteEvalCase,
  EVAL_CASE_PARAGRAPHS_MAX,
  EVAL_CASES_MAX,
  type EvalCaseOut,
  type ExpectedParagraphOut,
  hitTest,
  type HitOut,
  type HitTestOut,
  listEvalCases,
  listEvalRuns,
  type RetrievalTraceOut,
  updateEvalCase,
} from '@/api/knowledgeRetrieval';
import type { CursorPage } from '@/composables/useCursorList';
import { resetUserNames } from '@/composables/useUserNames';
import { findByText, flush, mount, probeTableColumns, typeInto, unmountAll } from '@/testing';
import EvalTab from './EvalTab.vue';

vi.mock('@/api/knowledgeRetrieval', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeRetrieval')>()),
  listEvalRuns: vi.fn(),
  getEvalRun: vi.fn(),
  submitEvalRun: vi.fn(),
  listEvalCases: vi.fn(),
  createEvalCase: vi.fn(),
  updateEvalCase: vi.fn(),
  deleteEvalCase: vi.fn(),
  hitTest: vi.fn(),
}));

vi.mock('@/api/directory', async (original) => ({
  ...(await original<typeof import('@/api/directory')>()),
  resolveUserNames: vi.fn(),
}));

function kb(actions: string[]): KnowledgeBaseOut {
  return { id: 'kb1', name: '制度', status: 'active', my_actions: actions } as KnowledgeBaseOut;
}

const VIEWER = kb(['view', 'use']);
const EDITOR = kb(['view', 'use', 'edit']);

function page<T>(items: T[], total = items.length): CursorPage<T> {
  return { items, next_cursor: null, has_more: false, total, total_capped: false };
}

function evalCase(id: string, expected: string[], stale: string[] = []): EvalCaseOut {
  return {
    id,
    question: `${id} 的问题`,
    expected_paragraph_ids: expected,
    stale_paragraph_ids: stale,
    created_by: 'u-me',
    created_at: '2026-12-19T08:00:00Z',
    updated_at: '2026-12-19T08:00:00Z',
  };
}

function hit(n: number): HitOut {
  return {
    paragraph_id: `p${n}`,
    document_id: 'd1',
    document_name: '员工手册.pdf',
    title_path: ['第一章', `第${n}节`],
    content: `段落${n}的正文`,
    page_start: n,
    page_end: n,
    chunk_ids: [`c${n}`],
    token_count: 20,
    scores: { rrf: 0.03, rerank: null, vector_distance: null },
  };
}

function expected(n: number): ExpectedParagraphOut {
  return {
    id: `p${n}`,
    document_id: 'd1',
    document_name: '员工手册.pdf',
    title_path: ['第一章', `第${n}节`],
    snippet: `段落${n}的正文`,
  };
}

function outcome(results: HitOut[]): HitTestOut {
  const trace = { query_terms: [], routes: [], rerank: null, candidates: [], total_ms: 1 };
  return { results, trace: trace as unknown as RetrievalTraceOut };
}

function problem(code: string): ProblemDetailError {
  const body: ProblemDetail = { type: 'about:blank', title: code, status: 409, code };
  return new ProblemDetailError(body);
}

function casesTable(): HTMLElement {
  return document.querySelector('.eval-cases') as HTMLElement;
}

function caseRows(): HTMLElement[] {
  return [...casesTable().querySelectorAll<HTMLElement>('.el-table__body tr')];
}

function dialog(): HTMLElement {
  return document.querySelector('.el-dialog') as HTMLElement;
}

function field(name: string): HTMLInputElement {
  return dialog().querySelector<HTMLInputElement>(`[name="${name}"]`) as HTMLInputElement;
}

function dialogButton(text: string): HTMLButtonElement {
  return findByText(text, 'button', dialog()) as HTMLButtonElement;
}

function pickedTags(): HTMLElement[] {
  return [...dialog().querySelectorAll<HTMLElement>('.eval-case-dialog__tag')];
}

function finderBoxes(): HTMLInputElement[] {
  return [...dialog().querySelectorAll<HTMLInputElement>('.hit-card input[type="checkbox"]')];
}

describe('EvalTab cases', () => {
  beforeEach(() => {
    vi.mocked(listEvalRuns).mockReset();
    vi.mocked(listEvalRuns).mockResolvedValue(page([]));
    vi.mocked(listEvalCases).mockReset();
    vi.mocked(listEvalCases).mockResolvedValue(
      page([evalCase('case1', ['p1', 'p2']), evalCase('case2', ['p1', 'old1'], ['old1'])]),
    );
    vi.mocked(hitTest).mockReset();
    vi.mocked(hitTest).mockResolvedValue(outcome([hit(1), hit(2), hit(3)]));
    vi.mocked(createEvalCase).mockReset();
    vi.mocked(updateEvalCase).mockReset();
    vi.mocked(deleteEvalCase).mockReset();
    vi.mocked(deleteEvalCase).mockResolvedValue();
    resetUserNames();
    vi.mocked(resolveUserNames)
      .mockReset()
      .mockResolvedValue([{ id: 'u2', display_name: '王五', username: 'wang', status: 'active' }]);
  });

  afterEach(unmountAll);

  it('lists the cases and marks stale paragraphs with a warning tag', async () => {
    mount(EvalTab, { kb: VIEWER });
    await flush();

    const rows = caseRows();
    expect(rows).toHaveLength(2);
    expect(rows[0]?.textContent).toContain('case1 的问题');
    expect(rows[0]?.querySelector('.el-tag')).toBeNull();
    const stale = rows[1]?.querySelector('.el-tag--warning');
    expect(stale?.textContent?.trim()).toBe('1');

    const probe = probeTableColumns();
    expect(probe.failures).toEqual([]);
    expect(probe.probed).toBeGreaterThan(0);
  });

  it('names expected paragraphs by document and heading, and who made the case', async () => {
    vi.mocked(listEvalCases).mockResolvedValue(
      page([
        {
          ...evalCase('case3', ['p1', 'p2', 'p3', 'old1'], ['old1']),
          created_by: 'u2',
          expected_paragraphs: [expected(1), expected(2), expected(3)],
        },
      ]),
    );
    vi.mocked(hitTest).mockResolvedValue(outcome([]));
    mount(EvalTab, { kb: EDITOR });
    await flush();

    const row = caseRows()[0] as HTMLElement;
    const names = [...row.querySelectorAll('.expected-paragraphs__name')].map((el) =>
      el.textContent?.trim(),
    );
    expect(names).toEqual(['员工手册.pdf · 第一章 / 第1节', '员工手册.pdf · 第一章 / 第2节']);
    expect(row.textContent).toContain('段落1的正文');
    expect(row.querySelector('.expected-paragraphs__more')?.textContent?.trim()).toBe('+1');
    expect(row.textContent).not.toContain('old1');
    await vi.waitFor(() => expect(row.textContent).toContain('王五'));
    expect(resolveUserNames).toHaveBeenCalledWith(['u2']);

    // 编辑时已选段落直接用名称，不显示 id；失效的叫「已失效的段落」
    findByText('编辑', 'button', row)?.click();
    await vi.waitFor(() => expect(pickedTags()).toHaveLength(4));
    expect(pickedTags().map((tag) => tag.textContent?.trim())).toEqual([
      '员工手册.pdf · 第1节',
      '员工手册.pdf · 第2节',
      '员工手册.pdf · 第3节',
      '已失效的段落',
    ]);
    expect(pickedTags()[3]?.classList.contains('el-tag--warning')).toBe(true);
  });

  it('gives create, edit and delete only to editors', async () => {
    mount(EvalTab, { kb: VIEWER });
    await flush();
    expect(findByText('新建用例')).toBeUndefined();
    expect(findByText('编辑')).toBeUndefined();
    expect(findByText('删除')).toBeUndefined();
    unmountAll();

    mount(EvalTab, { kb: EDITOR });
    await flush();
    expect(findByText('新建用例')).toBeDefined();
    expect(findByText('编辑', 'button', casesTable())).toBeDefined();
    expect(findByText('删除', 'button', casesTable())).toBeDefined();
  });

  it('blocks new cases at the limit and says so', async () => {
    vi.mocked(listEvalCases).mockResolvedValue(page([evalCase('case1', ['p1'])], EVAL_CASES_MAX));
    const { root } = mount(EvalTab, { kb: EDITOR });
    await flush();
    expect((findByText('新建用例') as HTMLButtonElement).disabled).toBe(true);
    expect(root.querySelector('.eval-cases__head')?.textContent).toContain('已达上限');
  });

  it('builds a case from paragraphs found with its question or another keyword', async () => {
    const created = evalCase('case3', ['p1', 'p3']);
    vi.mocked(createEvalCase).mockResolvedValue(created);
    mount(EvalTab, { kb: EDITOR });
    await flush();
    findByText('新建用例')?.click();
    await vi.waitFor(() => expect(document.querySelector('.el-dialog')).not.toBeNull());
    expect(dialogButton('保存').disabled).toBe(true);
    expect(dialogButton('找段落').disabled).toBe(true);

    typeInto(field('question'), '年假有几天');
    await flush();
    expect(field('keyword').placeholder).toBe('年假有几天');
    dialogButton('找段落').click();
    await flush();
    expect(hitTest).toHaveBeenLastCalledWith(
      'kb1',
      { query: '年假有几天' },
      expect.any(AbortSignal),
    );
    finderBoxes()[0]?.click();
    await flush();

    typeInto(field('keyword'), '休假');
    await flush();
    dialogButton('找段落').click();
    await flush();
    expect(hitTest).toHaveBeenLastCalledWith('kb1', { query: '休假' }, expect.any(AbortSignal));
    expect(finderBoxes()[0]?.checked).toBe(true);
    finderBoxes()[2]?.click();
    await flush();

    expect(pickedTags().map((tag) => tag.textContent?.trim())).toEqual([
      '员工手册.pdf · 第1节',
      '员工手册.pdf · 第3节',
    ]);
    expect(dialog().textContent).toContain(`2 / ${EVAL_CASE_PARAGRAPHS_MAX}`);
    pickedTags()[0]?.querySelector<HTMLElement>('.el-tag__close')?.click();
    await flush();
    finderBoxes()[0]?.click();
    await flush();

    dialogButton('保存').click();
    await flush();
    expect(createEvalCase).toHaveBeenCalledWith('kb1', {
      question: '年假有几天',
      expected_paragraph_ids: ['p3', 'p1'],
    });
    expect(listEvalCases).toHaveBeenCalledTimes(2);
  });

  it('edits a case: searches with its question at once and keeps stale paragraphs visible', async () => {
    vi.mocked(updateEvalCase).mockRejectedValueOnce(problem('EVAL_PARAGRAPH_INVALID'));
    vi.mocked(updateEvalCase).mockResolvedValueOnce(evalCase('case2', ['p1']));
    mount(EvalTab, { kb: EDITOR });
    await flush();

    findByText('编辑', 'button', caseRows()[1])?.click();
    await vi.waitFor(() => expect(hitTest).toHaveBeenCalledTimes(1));
    await flush();
    expect(hitTest).toHaveBeenCalledWith('kb1', { query: 'case2 的问题' }, expect.any(AbortSignal));
    expect(field('question').value).toBe('case2 的问题');
    const tags = pickedTags();
    expect(tags[0]?.textContent?.trim()).toBe('员工手册.pdf · 第1节');
    expect(tags[1]?.classList.contains('el-tag--warning')).toBe(true);
    expect(finderBoxes()[0]?.checked).toBe(true);

    dialogButton('保存').click();
    await flush();
    expect(dialog().querySelector('.el-alert')?.textContent).toContain('有期望段落已失效');

    tags[1]?.querySelector<HTMLElement>('.el-tag__close')?.click();
    await flush();
    dialogButton('保存').click();
    await flush();
    expect(updateEvalCase).toHaveBeenLastCalledWith('kb1', 'case2', {
      question: 'case2 的问题',
      expected_paragraph_ids: ['p1'],
    });
  });

  it('deletes a case after confirming', async () => {
    mount(EvalTab, { kb: EDITOR });
    await flush();
    findByText('删除', 'button', caseRows()[0])?.click();
    await vi.waitFor(() => expect(document.querySelector('.el-message-box')).not.toBeNull());
    const box = document.querySelector('.el-message-box') as HTMLElement;
    expect(box.textContent).toContain('删除后不能恢复');
    [...box.querySelectorAll<HTMLButtonElement>('.el-message-box__btns button')].at(-1)?.click();

    await vi.waitFor(() => expect(deleteEvalCase).toHaveBeenCalledWith('kb1', 'case1'));
    await vi.waitFor(() => expect(listEvalCases).toHaveBeenCalledTimes(2));
  });
});
