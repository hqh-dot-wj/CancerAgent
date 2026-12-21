import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import {
  type DocumentDetailOut,
  type DocumentOut,
  getDocument,
  importFaq,
  importWebPage,
  listDocuments,
  listParagraphs,
  refreshWebDocument,
  updateDocumentMeta,
} from '@/api/knowledgeDocuments';
import {
  addParagraphQuestions,
  createParagraph,
  listParagraphQuestions,
  updateParagraph,
} from '@/api/knowledgeParagraphs';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import DocumentDrawer from './DocumentDrawer.vue';
import DocumentsTab from './DocumentsTab.vue';

vi.mock('@/api/knowledgeDocuments', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeDocuments')>()),
  listDocuments: vi.fn(),
  getDocument: vi.fn(),
  listParagraphs: vi.fn(),
  importFaq: vi.fn(),
  importWebPage: vi.fn(),
  refreshWebDocument: vi.fn(),
  updateDocumentMeta: vi.fn(),
}));

vi.mock('@/api/knowledgeParagraphs', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeParagraphs')>()),
  createParagraph: vi.fn(),
  updateParagraph: vi.fn(),
  listParagraphQuestions: vi.fn(),
  addParagraphQuestions: vi.fn(),
}));

const EDITOR_KB = {
  id: 'kb1',
  name: '产品手册',
  status: 'active',
  allow_external_parse: true,
  figure_mode: 'off',
  my_actions: ['view', 'use', 'edit'],
} as KnowledgeBaseOut;

function makeDoc(id: string, patch: Partial<DocumentOut> = {}): DocumentOut {
  return {
    id,
    kb_id: 'kb1',
    name: '网页说明',
    mime_type: 'text/html',
    size_bytes: 512,
    sha256: 'a'.repeat(64),
    status: 'ready',
    stage: null,
    enabled: true,
    active_version: 1,
    build_version: null,
    page_count: null,
    error_code: null,
    error_detail: null,
    warnings: [],
    source_type: 'web',
    source_url: 'https://docs.example.com/guide',
    tags: ['v2'],
    expires_at: null,
    uploaded_by: 'u-me',
    created_at: '2026-12-21T08:00:00Z',
    updated_at: '2026-12-21T08:00:00Z',
    ...patch,
  };
}

function page<T>(items: T[]) {
  return { items, next_cursor: null, has_more: false, total: items.length, total_capped: false };
}

describe('DocumentsTab v2 multi-source & online paragraph governance', () => {
  beforeEach(() => {
    vi.mocked(listDocuments)
      .mockReset()
      .mockResolvedValue(page([makeDoc('d-web')]));
    vi.mocked(importFaq)
      .mockReset()
      .mockResolvedValue(makeDoc('d-faq', { source_type: 'faq' }));
    vi.mocked(importWebPage).mockReset().mockResolvedValue(makeDoc('d-web-2'));
    vi.mocked(refreshWebDocument)
      .mockReset()
      .mockResolvedValue({ document: makeDoc('d-web'), changed: false });
    vi.mocked(updateDocumentMeta).mockReset().mockResolvedValue(makeDoc('d-web'));
    vi.mocked(getDocument)
      .mockReset()
      .mockResolvedValue({
        ...makeDoc('d-web'),
        parse_report: {},
        paragraph_count: 1,
        chunk_count: 1,
      } as DocumentDetailOut);
    vi.mocked(listParagraphs)
      .mockReset()
      .mockResolvedValue(
        page([
          {
            id: 'p1',
            position: 0,
            title_path: ['总则'],
            content: '原段落内容',
            page_start: null,
            page_end: null,
            token_count: 8,
            enabled: true,
            question_count: 1,
          },
        ]),
      );
    vi.mocked(createParagraph).mockReset().mockResolvedValue({
      id: 'p2',
      position: 1,
      title_path: [],
      content: '新段落',
      page_start: null,
      page_end: null,
      token_count: 4,
      enabled: true,
      question_count: 0,
    });
    vi.mocked(updateParagraph)
      .mockReset()
      .mockResolvedValue({
        id: 'p1',
        position: 0,
        title_path: ['总则'],
        content: '纠偏后的内容',
        page_start: null,
        page_end: null,
        token_count: 8,
        enabled: false,
        question_count: 1,
      });
    vi.mocked(listParagraphQuestions)
      .mockReset()
      .mockResolvedValue([{ id: 'q1', paragraph_id: 'p1', question: '旧问法' }]);
    vi.mocked(addParagraphQuestions)
      .mockReset()
      .mockResolvedValue([{ id: 'q2', paragraph_id: 'p1', question: '新问法' }]);
  });

  afterEach(unmountAll);

  it('imports FAQ, imports web URLs and refreshes web documents incrementally', async () => {
    const { root } = mount(DocumentsTab, { kb: EDITOR_KB });
    await flush();
    const refreshBtn = findByText('刷新网页', 'button', root);
    expect(refreshBtn).toBeDefined();

    // 表格显示网页标记和业务标签
    expect(root.textContent).toContain('网页说明');
    expect(root.textContent).toContain('v2');

    // 刷新网页：内容未变时提示无变化
    refreshBtn?.click();
    await vi.waitFor(() => expect(refreshWebDocument).toHaveBeenCalledWith('kb1', 'd-web'));
    await vi.waitFor(() => expect(document.body.textContent).toContain('网页内容无变化'));

    // 导入问答对
    findByText('导入问答', 'button', root)?.click();
    await flush();
    typeInto(document.querySelector<HTMLInputElement>('input[name="faq_question"]')!, '如何红冲？');
    typeInto(
      document.querySelector<HTMLTextAreaElement>('textarea[name="faq_answer"]')!,
      '在报销单点红字冲销。',
    );
    await flush();
    findByText('导入')?.click();
    await vi.waitFor(() =>
      expect(importFaq).toHaveBeenCalledWith('kb1', {
        name: 'FAQ',
        tags: [],
        items: [
          {
            category: null,
            question: '如何红冲？',
            answer: '在报销单点红字冲销。',
            similar_questions: [],
          },
        ],
      }),
    );

    // 导入网页
    findByText('导入网页', 'button', root)?.click();
    await flush();
    typeInto(
      document.querySelector<HTMLInputElement>('input[name="web_url"]')!,
      'https://docs.example.com/faq',
    );
    await flush();
    findByText('抓取入库')?.click();
    await vi.waitFor(() =>
      expect(importWebPage).toHaveBeenCalledWith('kb1', {
        url: 'https://docs.example.com/faq',
        name: null,
        tags: [],
      }),
    );
  });

  it('edits paragraphs online and adds reverse paragraph questions inside DocumentDrawer', async () => {
    mount(DocumentDrawer, {
      kbId: 'kb1',
      documentId: 'd-web',
      editable: true,
      modelValue: true,
    });
    await vi.waitFor(() => expect(document.body.textContent).toContain('原段落内容'));

    const drawer = document.querySelector('.el-drawer') as HTMLElement;
    expect(drawer.textContent).toContain('https://docs.example.com/guide');

    // 打开关联问题弹窗并手工添加问法
    findByText('关联问题 1', 'button', drawer)?.click();
    await vi.waitFor(() => expect(document.body.textContent).toContain('旧问法'));
    const qBox = document.querySelector<HTMLTextAreaElement>(
      'textarea[name="paragraph_questions"]',
    )!;
    typeInto(qBox, '新问法');
    await flush();
    findByText('添加问法')?.click();
    await vi.waitFor(() =>
      expect(addParagraphQuestions).toHaveBeenCalledWith(
        { kbId: 'kb1', documentId: 'd-web', paragraphId: 'p1' },
        ['新问法'],
      ),
    );
  });
});
