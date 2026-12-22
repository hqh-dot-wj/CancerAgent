import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { type TermOut, updateTermSynonyms } from '@/api/knowledge';
import { findByText, flush, ME_ID, mount, typeInto, unmountAll } from '@/testing';
import TermSynonymsDialog from './TermSynonymsDialog.vue';

vi.mock('@/api/knowledge', async (original) => ({
  ...(await original<typeof import('@/api/knowledge')>()),
  updateTermSynonyms: vi.fn(),
}));

function term(synonyms: string[]): TermOut {
  return {
    id: 't1',
    term: '红冲',
    synonyms,
    created_by: ME_ID,
    created_at: '2026-12-02T08:00:00Z',
  };
}

function input(): HTMLInputElement | null {
  return document.querySelector<HTMLInputElement>('input[name="synonyms"]');
}

function tagTexts(): string[] {
  return [...document.querySelectorAll('.el-dialog .el-tag')].map(
    (tag) => tag.textContent?.trim() ?? '',
  );
}

async function add(value: string): Promise<void> {
  const box = input() as HTMLInputElement;
  typeInto(box, value);
  box.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
  await flush();
}

function open(current: TermOut) {
  const onSaved = vi.fn();
  mount(TermSynonymsDialog, { kbId: 'kb1', term: current, modelValue: true, onSaved });
  return onSaved;
}

describe('TermSynonymsDialog', () => {
  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('shows the synonyms as tags and caps each one at 64 characters', async () => {
    open(term(['冲销', '红字冲销']));
    await flush();
    expect(document.querySelector('.el-dialog__title')?.textContent).toBe('红冲 · 同义词');
    expect(tagTexts()).toEqual(['冲销', '红字冲销']);
    expect(input()?.getAttribute('maxlength')).toBe('64');
    expect(input()?.placeholder).toBe('同义词');
  });

  it('adds on Enter, skips duplicates the way the backend folds them and removes with the close icon', async () => {
    open(term(['冲销']));
    await flush();
    await add('费用冲销');
    await add('  费用冲销 ');
    await add('ＲＥＤ');
    await add('red');
    expect(tagTexts()).toEqual(['冲销', '费用冲销', 'ＲＥＤ']);

    document.querySelector<HTMLElement>('.el-dialog .el-tag__close')?.click();
    await flush();
    expect(tagTexts()).toEqual(['费用冲销', 'ＲＥＤ']);
  });

  it('hides the input once a term has 16 synonyms', async () => {
    open(term(Array.from({ length: 15 }, (_, index) => `词${index}`)));
    await flush();
    expect(input()).not.toBeNull();
    await add('第十六个');
    expect(tagTexts()).toHaveLength(16);
    expect(input()).toBeNull();
  });

  it('saves the list, including what is still in the input', async () => {
    vi.mocked(updateTermSynonyms).mockResolvedValue(term(['冲销', '红字冲销']));
    const onSaved = open(term(['冲销']));
    await flush();
    const box = input() as HTMLInputElement;
    typeInto(box, '红字冲销');
    box.dispatchEvent(new Event('blur'));
    await flush();
    findByText('保存')?.click();
    await vi.waitFor(() =>
      expect(updateTermSynonyms).toHaveBeenCalledWith('kb1', 't1', ['冲销', '红字冲销']),
    );
    await vi.waitFor(() => expect(onSaved).toHaveBeenCalledWith(term(['冲销', '红字冲销'])));
    expect(document.querySelector('.el-message')?.textContent).toContain('已保存');
  });

  it('shows which synonym the backend rejected under the field', async () => {
    vi.mocked(updateTermSynonyms).mockRejectedValue(
      new ProblemDetailError({
        type: 'about:blank',
        title: '术语不合法',
        status: 400,
        code: 'TERM_INVALID',
        detail: '「!!」：术语至少要含一个字母、数字或汉字',
      }),
    );
    open(term(['!!']));
    await flush();
    findByText('保存')?.click();
    await vi.waitFor(() =>
      expect(document.querySelector('.el-form-item__error')?.textContent?.trim()).toBe(
        '「!!」：术语至少要含一个字母、数字或汉字',
      ),
    );
  });
});
