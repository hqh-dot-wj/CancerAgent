import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getModelDefaults, type KnowledgeBaseOut, listDocumentTags } from '@/api/knowledge';
import { hitTest, type HitTestOut, type RetrievalTraceOut } from '@/api/knowledgeRetrieval';
import type { ModelRouteOut } from '@/api/modelHub';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import HitTestTab from './HitTestTab.vue';

vi.mock('@/api/knowledge', async (original) => ({
  ...(await original<typeof import('@/api/knowledge')>()),
  listDocumentTags: vi.fn(),
  getModelDefaults: vi.fn(),
}));

vi.mock('@/api/knowledgeRetrieval', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeRetrieval')>()),
  hitTest: vi.fn(),
}));

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: vi.fn().mockResolvedValue([]),
  listRoutes: vi
    .fn()
    .mockResolvedValue([
      { id: 'r1', alias: '@chat', category: 'llm', status: 'enabled' } as ModelRouteOut,
    ]),
  listEmbeddingSpaces: vi.fn().mockResolvedValue([]),
}));

const VIEW = ['view', 'use'];
const EDIT = ['view', 'use', 'edit'];

function kb(actions: string[], extra: Partial<KnowledgeBaseOut> = {}): KnowledgeBaseOut {
  return {
    id: 'kb1',
    name: '制度',
    status: 'active',
    rerank_model_or_route: null,
    query_model_or_route: null,
    retrieval_defaults: { top_n: 5, rewrite_query: false },
    my_actions: actions,
    ...extra,
  } as KnowledgeBaseOut;
}

const TRACE = {
  query_terms: ['年假'],
  options: { top_n: 5, rerank: true },
  routes: [],
  rerank: null,
  candidates: [],
  total_ms: 10,
} as unknown as RetrievalTraceOut;

async function searchFor(question: string): Promise<void> {
  typeInto(document.querySelector<HTMLTextAreaElement>('textarea[name="query"]')!, question);
  await flush();
  findByText('检索')?.click();
  await flush();
}

function sentOptions(): unknown {
  return vi.mocked(hitTest).mock.calls.at(-1)?.[1].options;
}

function selectOf(label: string): HTMLElement {
  return document
    .querySelector(`input[aria-label="${label}"]`)
    ?.closest('.el-select__wrapper') as HTMLElement;
}

function dropdownItem(text: string): HTMLElement | undefined {
  return [...document.querySelectorAll<HTMLElement>('.el-select-dropdown__item')].find((item) =>
    item.textContent?.includes(text),
  );
}

function placeholderOf(label: string): string {
  return selectOf(label)?.querySelector('.el-select__placeholder')?.textContent?.trim() ?? '';
}

function rewriteSwitch(): HTMLElement {
  return document
    .querySelector('input[name="rewrite_query"]')
    ?.closest('.el-switch') as HTMLElement;
}

function rewriteHint(): string {
  return document.querySelector('.retrieval-params__hint')?.textContent?.trim() ?? '';
}

describe('retrieval parameters', () => {
  beforeEach(() => {
    vi.mocked(hitTest)
      .mockReset()
      .mockResolvedValue({ results: [], trace: TRACE } as HitTestOut);
    vi.mocked(listDocumentTags)
      .mockReset()
      .mockResolvedValue([
        { tag: '财务', count: 12 },
        { tag: '制度', count: 3 },
      ]);
    vi.mocked(getModelDefaults).mockResolvedValue({ ocr: true, rerank: true, figure: true });
  });

  afterEach(unmountAll);

  it('picks tag filters from the document tags, loading them on first open only', async () => {
    mount(HitTestTab, { kb: kb(VIEW) });
    await flush();
    expect(listDocumentTags).not.toHaveBeenCalled();

    selectOf('标签').click();
    await vi.waitFor(() => expect(dropdownItem('财务')).toBeDefined());
    expect(listDocumentTags).toHaveBeenCalledWith('kb1', expect.any(AbortSignal));
    expect(dropdownItem('财务')?.textContent?.replace(/\s+/g, '')).toBe('财务12');
    dropdownItem('财务')?.click();
    await flush();

    await searchFor('年假');
    expect(sentOptions()).toEqual({ rerank: true, tags: ['财务'] });
    selectOf('标签').click();
    await flush();
    selectOf('标签').click();
    await flush();
    expect(listDocumentTags).toHaveBeenCalledTimes(1);
  });

  it('names the rerank model of the knowledge base, else the platform default if there is one', async () => {
    mount(HitTestTab, { kb: kb(EDIT) });
    await flush();
    expect(placeholderOf('重排模型')).toBe('默认');
    unmountAll();

    vi.mocked(getModelDefaults).mockResolvedValue({ ocr: true, rerank: false, figure: true });
    mount(HitTestTab, { kb: kb(EDIT) });
    await flush();
    expect(placeholderOf('重排模型')).toBe('未配置');
    unmountAll();

    mount(HitTestTab, { kb: kb(EDIT, { rerank_model_or_route: '@rerank' }) });
    await flush();
    expect(placeholderOf('重排模型')).toBe('@rerank');
  });

  it('keeps rewriting off without a rewrite model and says so next to the switch', async () => {
    mount(HitTestTab, { kb: kb(VIEW) });
    await flush();
    expect(rewriteSwitch().classList.contains('is-disabled')).toBe(true);
    expect(rewriteHint()).toBe('未配置改写模型');
  });

  it('lets viewers rewrite with the model set on the knowledge base, sending no model', async () => {
    mount(HitTestTab, { kb: kb(VIEW, { query_model_or_route: '@chat' }) });
    await flush();
    expect(rewriteSwitch().classList.contains('is-disabled')).toBe(false);
    expect(rewriteHint()).toBe('');
    expect(document.querySelector('[aria-label="改写模型"]')).toBeNull();

    rewriteSwitch().click();
    await flush();
    await searchFor('年假');
    expect(sentOptions()).toEqual({ rerank: true, rewrite_query: true });
  });

  it('starts from the default of the knowledge base and can turn rewriting off', async () => {
    const base = kb(VIEW, {
      query_model_or_route: '@chat',
      retrieval_defaults: {
        top_n: 5,
        rewrite_query: true,
      } as KnowledgeBaseOut['retrieval_defaults'],
    });
    mount(HitTestTab, { kb: base });
    await flush();
    expect(rewriteSwitch().classList.contains('is-checked')).toBe(true);
    await searchFor('年假');
    expect(sentOptions()).toBeNull();

    rewriteSwitch().click();
    await flush();
    await searchFor('年假');
    expect(sentOptions()).toEqual({ rerank: true, rewrite_query: false });
  });

  it('lets editors pick a rewrite model, which unlocks the switch', async () => {
    mount(HitTestTab, { kb: kb(EDIT) }, { permissions: ['model.read'] });
    await flush();
    expect(rewriteSwitch().classList.contains('is-disabled')).toBe(true);

    selectOf('改写模型').click();
    await vi.waitFor(() => expect(dropdownItem('@chat')).toBeDefined());
    dropdownItem('@chat')?.click();
    await flush();
    expect(rewriteSwitch().classList.contains('is-disabled')).toBe(false);
    rewriteSwitch().click();
    await flush();

    await searchFor('年假');
    expect(sentOptions()).toEqual({
      rerank: true,
      rewrite_query: true,
      query_model_or_route: '@chat',
    });
  });

  it('sends a token budget, with the default as the placeholder', async () => {
    mount(HitTestTab, {
      kb: kb(VIEW, {
        retrieval_defaults: {
          top_n: 5,
          token_budget: 3000,
        } as KnowledgeBaseOut['retrieval_defaults'],
      }),
    });
    await flush();
    const budget = document.querySelector<HTMLInputElement>('input[name="token_budget"]')!;
    expect(budget.placeholder).toBe('3000');
    typeInto(budget, '1200');
    budget.dispatchEvent(new Event('change', { bubbles: true }));
    await flush();
    await searchFor('年假');
    expect(sentOptions()).toEqual({ rerank: true, token_budget: 1200 });
  });
});
