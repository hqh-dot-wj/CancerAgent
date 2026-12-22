import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  addTerms,
  type KnowledgeBaseOut,
  listTerms,
  removeTerm,
  type TermOut,
  updateTermSynonyms,
} from '@/api/knowledge';
import { resolveUserNames } from '@/api/directory';
import { resetUserNames } from '@/composables/useUserNames';
import {
  findByText,
  flush,
  ME_ID,
  mount,
  probeTableColumns,
  typeInto,
  unmountAll,
} from '@/testing';
import TermsTab from './TermsTab.vue';

vi.mock('@/api/knowledge', async (original) => ({
  ...(await original<typeof import('@/api/knowledge')>()),
  listTerms: vi.fn(),
  addTerms: vi.fn(),
  updateTermSynonyms: vi.fn(),
  removeTerm: vi.fn(),
}));

vi.mock('@/api/directory', () => ({ USER_NAMES_BATCH_MAX: 100, resolveUserNames: vi.fn() }));

const EDITOR = ['view', 'use', 'edit'];

function kb(actions: string[], status: KnowledgeBaseOut['status'] = 'active'): KnowledgeBaseOut {
  return { id: 'kb1', name: '制度库', status, my_actions: actions } as KnowledgeBaseOut;
}

function term(id: string, value: string, createdBy = ME_ID, synonyms: string[] = []): TermOut {
  return {
    id,
    term: value,
    synonyms,
    created_by: createdBy,
    created_at: '2026-12-02T08:00:00Z',
  };
}

function page(items: TermOut[]) {
  return { items, next_cursor: null, has_more: false, total: items.length, total_capped: false };
}

function textarea(): HTMLTextAreaElement {
  return document.querySelector<HTMLTextAreaElement>(
    'textarea[name="terms"]',
  ) as HTMLTextAreaElement;
}

async function openDialog(): Promise<void> {
  findByText('添加术语')?.click();
  await flush();
}

describe('TermsTab', () => {
  beforeEach(() => {
    vi.mocked(listTerms).mockResolvedValue(
      page([term('t1', 'rrf'), term('t2', '混合检索', 'u-alice'), term('t3', 'bm25', 'u-gone')]),
    );
    vi.mocked(resolveUserNames).mockResolvedValue([
      { id: 'u-alice', display_name: '爱丽丝', username: 'alice', status: 'active' },
    ]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
    resetUserNames();
  });

  it('lists terms with who added them and renders every column for a row without fields', async () => {
    const { root } = mount(TermsTab, { kb: kb(EDITOR) });
    await flush();
    expect(listTerms).toHaveBeenCalledWith('kb1', undefined, { q: '' });
    expect(root.textContent).toContain('混合检索');
    expect(root.textContent).toContain('我');
    await vi.waitFor(() => expect(root.textContent).toContain('爱丽丝'));
    // 查不到的人退回显示 id；自己不用查
    expect(root.textContent).toContain('u-gone');
    expect(resolveUserNames).toHaveBeenCalledWith(['u-alice', 'u-gone']);
    const probe = probeTableColumns();
    expect(probe.failures).toEqual([]);
    expect(probe.probed).toBeGreaterThan(0);
  });

  it('searches terms and synonyms by keyword, for viewers too', async () => {
    mount(TermsTab, { kb: kb(['view']) });
    await flush();
    const box = document.querySelector<HTMLInputElement>('input[aria-label="术语"]');
    expect(box?.getAttribute('maxlength')).toBe('64');
    typeInto(box as HTMLInputElement, ' 冲销 ');
    box?.dispatchEvent(new Event('change'));
    await vi.waitFor(() =>
      expect(listTerms).toHaveBeenLastCalledWith('kb1', undefined, { q: '冲销' }),
    );
  });

  it('gives viewers and deleting knowledge bases no add or delete', async () => {
    for (const current of [kb(['view', 'use']), kb(EDITOR, 'deleting')]) {
      mount(TermsTab, { kb: current });
      await flush();
      expect(findByText('添加术语')).toBeUndefined();
      expect(findByText('删除')).toBeUndefined();
      unmountAll();
    }
  });

  it('submits split, de-duplicated terms and tells how many were new', async () => {
    vi.mocked(addTerms).mockResolvedValue([term('t3', '向量数据库')]);
    mount(TermsTab, { kb: kb(EDITOR) });
    await flush();
    await openDialog();
    expect(findByText('添加')?.hasAttribute('disabled')).toBe(true);

    typeInto(textarea(), '向量数据库\nRRF，rrf、 \n混合检索');
    await flush();
    findByText('添加 3 个')?.click();
    await flush();

    expect(addTerms).toHaveBeenCalledWith('kb1', ['向量数据库', 'RRF', '混合检索']);
    await vi.waitFor(() => expect(document.body.textContent).toContain('新增 1 个，2 个已有'));
    expect(listTerms).toHaveBeenCalledTimes(2);
  });

  it('refuses more than 200 terms at a time', async () => {
    mount(TermsTab, { kb: kb(EDITOR) });
    await flush();
    await openDialog();
    const many = Array.from({ length: 201 }, (_, index) => `词${index}`).join('\n');
    typeInto(textarea(), many);
    await vi.waitFor(() => expect(document.body.textContent).toContain('一次最多 200 个'));
    expect(findByText('添加 201 个')?.hasAttribute('disabled')).toBe(true);
  });

  it('shows which term the backend rejected', async () => {
    vi.mocked(addTerms).mockRejectedValue(
      new ProblemDetailError({
        type: 'about:blank',
        title: '术语不合法',
        status: 400,
        code: 'TERM_INVALID',
        detail: '「!!」：术语至少要含一个字母、数字或汉字',
      }),
    );
    mount(TermsTab, { kb: kb(EDITOR) });
    await flush();
    await openDialog();
    typeInto(textarea(), '!!');
    await flush();
    findByText('添加 1 个')?.click();
    await vi.waitFor(() =>
      expect(document.querySelector('.el-form-item__error')?.textContent?.trim()).toBe(
        '「!!」：术语至少要含一个字母、数字或汉字',
      ),
    );
  });

  it('deletes a term after confirming', async () => {
    vi.mocked(removeTerm).mockResolvedValue();
    mount(TermsTab, { kb: kb(EDITOR) });
    await flush();
    findByText('删除')?.click();
    const box = await vi.waitFor(() => {
      const found = document.querySelector('.el-message-box');
      expect(found).not.toBeNull();
      return found as HTMLElement;
    });
    expect(box.textContent).toContain('删除后，检索时不再把「rrf」当作一个词。');
    [...box.querySelectorAll<HTMLButtonElement>('.el-message-box__btns button')].at(-1)?.click();
    await vi.waitFor(() => expect(removeTerm).toHaveBeenCalledWith('kb1', 't1'));
  });

  it('edits synonyms of an existing term and reloads the list', async () => {
    vi.mocked(listTerms).mockResolvedValue(page([term('t1', '红冲', ME_ID, ['冲销'])]));
    vi.mocked(updateTermSynonyms).mockResolvedValue(
      term('t1', '红冲', ME_ID, ['费用冲销', '红字冲销']),
    );
    const { root } = mount(TermsTab, { kb: kb(EDITOR) });
    await flush();
    expect(root.textContent).toContain('冲销');

    [...root.querySelectorAll('button')]
      .find((btn) => btn.textContent?.trim() === '同义词')
      ?.click();
    await flush();
    const dialog = document.querySelector('.el-dialog') as HTMLElement;
    expect(dialog.querySelector('.el-tag')?.textContent?.trim()).toBe('冲销');
    dialog.querySelector<HTMLElement>('.el-tag__close')?.click();
    await flush();
    const box = dialog.querySelector<HTMLInputElement>(
      'input[name="synonyms"]',
    ) as HTMLInputElement;
    for (const value of ['费用冲销', '红字冲销']) {
      typeInto(box, value);
      box.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
      await flush();
    }
    findByText('保存')?.click();
    await vi.waitFor(() =>
      expect(updateTermSynonyms).toHaveBeenCalledWith('kb1', 't1', ['费用冲销', '红字冲销']),
    );
  });
});
