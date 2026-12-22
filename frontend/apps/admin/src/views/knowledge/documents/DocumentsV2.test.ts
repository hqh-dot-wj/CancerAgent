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
    attempts: 0,
    stage_timings: {},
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
            origin: 'parsed',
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
      origin: 'parsed',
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
        origin: 'parsed',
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

  it('edits paragraphs online inside DocumentDrawer and tells the page to refresh its figures', async () => {
    const onChanged = vi.fn();
    mount(DocumentDrawer, {
      kbId: 'kb1',
      documentId: 'd-web',
      editable: true,
      modelValue: true,
      onChanged,
    });
    await vi.waitFor(() => expect(document.body.textContent).toContain('原段落内容'));
    const drawer = document.querySelector('.el-drawer') as HTMLElement;
    expect(drawer.textContent).toContain('https://docs.example.com/guide');
    const ref = { kbId: 'kb1', documentId: 'd-web', paragraphId: 'p1' };

    // 编辑：标题路径是条目输入，正文按后端上限 16000 字
    findByText('编辑', 'button', drawer)?.click();
    await flush();
    const dialog = document
      .querySelector('textarea[name="paragraph_content"]')
      ?.closest('.el-dialog') as HTMLElement;
    expect(dialog.querySelector('.el-tag')?.textContent?.trim()).toBe('总则');
    expect(
      dialog.querySelector('input[name="paragraph_title_path"]')?.getAttribute('maxlength'),
    ).toBe('200');
    const content = dialog.querySelector<HTMLTextAreaElement>(
      'textarea[name="paragraph_content"]',
    )!;
    expect(content.getAttribute('maxlength')).toBe('16000');
    typeInto(content, '纠偏后的内容');
    await flush();
    findByText('保存', 'button', dialog)?.click();
    await vi.waitFor(() =>
      expect(updateParagraph).toHaveBeenCalledWith(ref, {
        title_path: ['总则'],
        content: '纠偏后的内容',
      }),
    );
    await vi.waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));

    // 段落启停也会改知识库读数
    drawer.querySelector<HTMLElement>('.paragraph-item .el-switch')?.click();
    await vi.waitFor(() => expect(updateParagraph).toHaveBeenCalledWith(ref, { enabled: false }));
    await vi.waitFor(() => expect(onChanged).toHaveBeenCalledTimes(2));
  });

  it('adds reverse paragraph questions and says when they all exist already', async () => {
    const onChanged = vi.fn();
    mount(DocumentDrawer, {
      kbId: 'kb1',
      documentId: 'd-web',
      editable: true,
      modelValue: true,
      onChanged,
    });
    await vi.waitFor(() => expect(document.body.textContent).toContain('原段落内容'));
    const drawer = document.querySelector('.el-drawer') as HTMLElement;

    findByText('关联问题 1', 'button', drawer)?.click();
    await vi.waitFor(() => expect(document.body.textContent).toContain('旧问法'));
    const qBox = document.querySelector<HTMLTextAreaElement>(
      'textarea[name="paragraph_questions"]',
    )!;
    typeInto(qBox, '新问法\n旧问法');
    await flush();
    findByText('添加问法')?.click();
    await vi.waitFor(() =>
      expect(addParagraphQuestions).toHaveBeenCalledWith(
        { kbId: 'kb1', documentId: 'd-web', paragraphId: 'p1' },
        ['新问法', '旧问法'],
      ),
    );
    await vi.waitFor(() =>
      expect(document.querySelector('.el-message')?.textContent).toContain('新增 1 条，1 条已有'),
    );
    await vi.waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));

    vi.mocked(addParagraphQuestions).mockResolvedValueOnce([]);
    typeInto(qBox, '旧问法');
    await flush();
    findByText('添加问法')?.click();
    await vi.waitFor(() =>
      expect([...document.querySelectorAll('.el-message')].at(-1)?.textContent).toContain('已存在'),
    );
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it('refuses more than 20 questions or one longer than 300 characters', async () => {
    mount(DocumentDrawer, { kbId: 'kb1', documentId: 'd-web', editable: true, modelValue: true });
    await vi.waitFor(() => expect(document.body.textContent).toContain('原段落内容'));
    findByText('关联问题 1', 'button')?.click();
    await vi.waitFor(() => expect(document.body.textContent).toContain('旧问法'));
    const qBox = document.querySelector<HTMLTextAreaElement>(
      'textarea[name="paragraph_questions"]',
    )!;
    const addButton = () => findByText('添加问法') as HTMLButtonElement;

    typeInto(qBox, Array.from({ length: 21 }, (_, index) => `问法${index}`).join('\n'));
    await flush();
    expect(document.body.textContent).toContain('一次最多 20 条');
    expect(addButton().disabled).toBe(true);

    typeInto(qBox, '问'.repeat(301));
    await flush();
    expect(document.body.textContent).toContain('每条最多 300 字');
    expect(addButton().disabled).toBe(true);
  });
});
