import { afterEach, describe, expect, it, vi } from 'vitest';
import { type EvalCaseOut, listEvalCases } from '@/api/knowledgeRetrieval';
import { i18n } from '@/plugins/i18n';
import { listAllEvalCases, mrr, percent, runErrorText } from './evalFormat';

vi.mock('@/api/knowledgeRetrieval', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeRetrieval')>()),
  listEvalCases: vi.fn(),
}));

const zh = { t: (key: string) => i18n.global.t(key), te: (key: string) => i18n.global.te(key) };

function cases(...ids: string[]): EvalCaseOut[] {
  return ids.map((id) => ({ id, question: id }) as EvalCaseOut);
}

describe('eval formatting', () => {
  afterEach(() => {
    vi.mocked(listEvalCases).mockReset();
  });

  it('shows ratios as percentages and MRR with three decimals', () => {
    expect(percent(0.8333)).toBe('83.3%');
    expect(percent(1)).toBe('100%');
    expect(percent(0)).toBe('0%');
    expect(percent(null)).toBe('—');
    expect(mrr(0.5)).toBe('0.500');
    expect(mrr(undefined)).toBe('—');
  });

  it('explains run failures by their code', () => {
    expect(runErrorText('EVAL_CASES_EMPTY', zh)).toBe('用例都已失效');
    expect(runErrorText('EVAL_FAILED', zh)).toBe('评测出错');
    expect(runErrorText('SOMETHING_NEW', zh)).toBe('SOMETHING_NEW');
    expect(runErrorText(null, zh)).toBe('');
  });

  it('follows the cursor to load the whole evaluation set', async () => {
    vi.mocked(listEvalCases)
      .mockResolvedValueOnce({
        items: cases('a', 'b'),
        next_cursor: 'c1',
        has_more: true,
        total: 3,
        total_capped: false,
      })
      .mockResolvedValueOnce({
        items: cases('c'),
        next_cursor: null,
        has_more: false,
        total: 3,
        total_capped: false,
      });

    const all = await listAllEvalCases('kb1');
    expect(all.map((item) => item.id)).toEqual(['a', 'b', 'c']);
    expect(vi.mocked(listEvalCases).mock.calls.map((call) => call[1])).toEqual([undefined, 'c1']);
  });
});
