import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { addTerms, type TermOut } from '@/api/knowledge';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import QueryTermsEditor from './QueryTermsEditor.vue';

vi.mock('@/api/knowledge', async (original) => ({
  ...(await original<typeof import('@/api/knowledge')>()),
  addTerms: vi.fn(),
}));

const TRACE = { query_terms: ['红冲', '报销'], expanded_terms: ['费用冲销'] };

function open(editable = true) {
  const onRerun = vi.fn();
  const mounted = mount(QueryTermsEditor, { kbId: 'kb1', trace: TRACE, editable, onRerun });
  return { ...mounted, onRerun };
}

function tags(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>('.query-terms__tag')];
}

async function addSynonym(term: string, synonym: string): Promise<void> {
  tags()
    .find((el) => el.textContent?.includes(term))
    ?.click();
  await flush();
  const input = document.querySelector<HTMLInputElement>('input[name="reverse_synonym"]');
  expect(input?.getAttribute('maxlength')).toBe('64');
  typeInto(input as HTMLInputElement, synonym);
  await flush();
  findByText('保存')?.click();
  await flush();
}

function message(): string {
  return document.querySelector('.el-message')?.textContent ?? '';
}

describe('QueryTermsEditor', () => {
  beforeEach(() => {
    vi.mocked(addTerms).mockReset();
  });

  afterEach(unmountAll);

  it('adds a synonym to a query term and replays when the term changed', async () => {
    vi.mocked(addTerms).mockResolvedValue([{ id: 't1', term: '红冲' } as TermOut]);
    const { onRerun } = open();
    await flush();
    expect(document.body.textContent).toContain('费用冲销');
    await addSynonym('红冲', '红字冲销');
    expect(addTerms).toHaveBeenCalledWith('kb1', ['红冲 = 红字冲销']);
    await vi.waitFor(() => expect(message()).toContain('已保存'));
    expect(onRerun).toHaveBeenCalledTimes(1);
    expect(document.querySelector('input[name="reverse_synonym"]')).toBeNull();
  });

  it('says nothing changed when the backend already had the synonym, and does not replay', async () => {
    vi.mocked(addTerms).mockResolvedValue([]);
    const { onRerun } = open();
    await flush();
    await addSynonym('报销', '报账');
    await vi.waitFor(() => expect(message()).toContain('没有变化'));
    expect(document.body.textContent).not.toContain('已保存');
    expect(onRerun).not.toHaveBeenCalled();
  });

  it('shows the terms but no synonym editing to viewers', async () => {
    open(false);
    await flush();
    expect(tags().map((tag) => tag.textContent?.trim())).toEqual(['红冲', '报销']);
    tags()[0]?.click();
    await flush();
    expect(document.querySelector('input[name="reverse_synonym"]')).toBeNull();
  });
});
