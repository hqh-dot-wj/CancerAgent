import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, type MockInstance, vi } from 'vitest';
import {
  type DocumentDetailOut,
  getDocument,
  listParagraphs,
  type ParagraphOut,
} from '@/api/knowledgeDocuments';
import type { CursorPage } from '@/composables/useCursorList';
import { findByText, flush, mount, unmountAll } from '@/testing';
import DocumentDrawer from './DocumentDrawer.vue';

vi.mock('@/api/knowledgeDocuments', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/knowledgeDocuments')>()),
  getDocument: vi.fn(),
  listParagraphs: vi.fn(),
}));

const SHA = '0123456789abcdef'.repeat(4);

function detail(patch: Partial<DocumentDetailOut> = {}): DocumentDetailOut {
  return {
    id: 'd1',
    kb_id: 'kb1',
    name: '员工手册.pdf',
    mime_type: 'application/pdf',
    size_bytes: 2048,
    sha256: SHA,
    status: 'ready',
    stage: null,
    enabled: true,
    active_version: 2,
    build_version: null,
    page_count: 12,
    error_code: null,
    error_detail: null,
    warnings: [],
    source_type: 'file',
    tags: [],
    uploaded_by: 'u-alice',
    attempts: 0,
    stage_timings: {},
    created_at: '2026-12-20T08:00:00Z',
    updated_at: '2026-12-20T08:00:00Z',
    parse_report: {},
    paragraph_count: 2,
    chunk_count: 4,
    question_count: 0,
    edited_paragraph_count: 0,
    added_paragraph_count: 0,
    removed_paragraph_count: 0,
    ...patch,
  };
}

function paragraph(id: string, patch: Partial<ParagraphOut> = {}): ParagraphOut {
  return {
    id,
    position: 0,
    title_path: [],
    content: `段落 ${id}`,
    page_start: null,
    page_end: null,
    token_count: 10,
    enabled: true,
    question_count: 0,
    origin: 'parsed',
    ...patch,
  };
}

function page<T>(items: T[]): CursorPage<T> {
  return { items, next_cursor: null, has_more: false, total: items.length, total_capped: false };
}

function drawer(): HTMLElement {
  return document.querySelector('.el-drawer') as HTMLElement;
}

/** 解析报告里某个标签对应的值 */
function valueOf(root: HTMLElement, label: string): string | undefined {
  return findByText(
    label,
    '.el-descriptions__label',
    root,
  )?.nextElementSibling?.textContent?.trim();
}

async function open(): Promise<HTMLElement> {
  mount(DocumentDrawer, { kbId: 'kb1', documentId: 'd1', modelValue: true });
  await vi.waitFor(() => expect(drawer()?.textContent).toContain('员工手册.pdf'));
  await flush();
  return drawer();
}

describe('DocumentDrawer', () => {
  beforeEach(() => {
    vi.mocked(getDocument).mockReset().mockResolvedValue(detail());
    vi.mocked(listParagraphs)
      .mockReset()
      .mockResolvedValue(page([paragraph('p1')]));
  });

  afterEach(unmountAll);

  it('is named after the file and shows the fingerprint prefix, uploader and version', async () => {
    const root = await open();

    const titleId = root.getAttribute('aria-labelledby') ?? '';
    expect(document.getElementById(titleId)?.textContent).toBe('员工手册.pdf');
    expect(root.querySelector('code')?.textContent).toBe('0123456789ab');
    expect(root.textContent).toContain('u-alice');
    expect(root.textContent).toContain('版本');
    expect(getDocument).toHaveBeenCalledWith('kb1', 'd1', expect.any(AbortSignal));
  });

  it('summarizes the parse report when there is one', async () => {
    vi.mocked(getDocument).mockResolvedValue(
      detail({
        parse_report: {
          plugin: 'pdf',
          pages_total: 12,
          pages_local: 10,
          pages_ocr: 2,
          ocr_model: 'paddle-vl-parser',
          ocr_cost_cny: 0.32,
          warnings: ['ocr_skipped_pages:3,7'],
        },
      }),
    );
    const root = await open();

    expect(root.textContent).toContain('解析报告');
    expect(valueOf(root, '解析器')).toBe('pdf');
    expect(valueOf(root, '总页数')).toBe('12');
    expect(valueOf(root, '本地页数')).toBe('10');
    expect(valueOf(root, 'OCR 页数')).toBe('2');
    expect(valueOf(root, 'OCR 模型')).toBe('paddle-vl-parser');
    expect(valueOf(root, 'OCR 花费')).toBe('0.32 元');
    expect(root.textContent).toContain('第 3、7 页未识别');
    expect(root.textContent).not.toContain('图片');
  });

  it('leaves out the OCR model and cost when nothing went to OCR', async () => {
    vi.mocked(getDocument).mockResolvedValue(
      detail({
        parse_report: {
          pages_total: 3,
          pages_local: 3,
          pages_ocr: 0,
          ocr_model: null,
          ocr_cost_cny: 0,
        },
      }),
    );
    const root = await open();
    expect(valueOf(root, 'OCR 页数')).toBe('0');
    expect(root.textContent).not.toContain('OCR 模型');
    expect(root.textContent).not.toContain('OCR 花费');
  });

  it('counts figures and translates the warnings about them', async () => {
    vi.mocked(getDocument).mockResolvedValue(
      detail({
        parse_report: {
          plugin: 'docx',
          figures: {
            found: 14,
            content: 3,
            filtered: { small: 9, repeated: 1 },
            unreadable: { placeholder: 1 },
          },
          warnings: [
            'figures_not_described:3',
            'figures_unreadable:1',
            'ocr_rejected:MODEL_NOT_FOUND_OR_DISABLED',
            'pdf_outline_missing',
          ],
        },
      }),
    );
    const root = await open();

    const label = findByText('图片', '.el-descriptions__label', root);
    expect(label?.nextElementSibling?.textContent?.trim()).toBe(
      '14 处 · 待识别 3 · 已过滤 10 · 未取到 1（占位图 1）',
    );
    const tags = [...root.querySelectorAll('.document-drawer__warnings .el-tag')].map((tag) =>
      tag.textContent?.trim(),
    );
    expect(tags).toEqual([
      '3 处图片未识别',
      '1 处图片未取到',
      'OCR 不可用：模型已停用或已删除',
      'pdf_outline_missing',
    ]);
    expect(root.textContent).not.toContain('总页数');
  });

  it('counts what image recognition made of the figures, with its model and cost', async () => {
    vi.mocked(getDocument).mockResolvedValue(
      detail({
        parse_report: {
          plugin: 'docx',
          figures: {
            found: 14,
            content: 6,
            filtered: { small: 7 },
            unreadable: { placeholder: 1 },
            described: 3,
            decorative: 1,
            failed: 1,
            model: 'qwen-vl-max',
            tokens_in: 812,
            tokens_out: 260,
            cost_cny: 0.0024,
          },
          warnings: ['figures_not_described:1', 'figures_failed:1', 'figures_unreadable:1'],
        },
      }),
    );
    const root = await open();

    const label = findByText('图片', '.el-descriptions__label', root);
    expect(label?.nextElementSibling?.textContent?.trim()).toBe(
      '14 处 · 已识别 3 · 识别失败 1 · 未识别 1 · 已过滤 8 · 未取到 1（占位图 1）',
    );
    const tags = [...root.querySelectorAll('.document-drawer__warnings .el-tag')].map((tag) =>
      tag.textContent?.trim(),
    );
    expect(tags).toEqual(['1 处图片未识别', '1 处图片识别失败', '1 处图片未取到']);
    expect(valueOf(root, '图片识别模型')).toBe('qwen-vl-max');
    expect(valueOf(root, '图片识别花费')).toBe('0.0024 元');
    // 用量不显示：花费已经说明了要付多少钱
    expect(root.textContent).not.toContain('812');
    expect(root.textContent).not.toContain('260');
  });

  it('names the reason when the gateway turned image recognition away', async () => {
    vi.mocked(getDocument).mockResolvedValue(
      detail({
        parse_report: {
          plugin: 'pdf',
          figures: { found: 2, content: 2, described: 0, decorative: 0, failed: 0 },
          warnings: ['figures_rejected:MODEL_DATA_SOVEREIGNTY_VIOLATION'],
        },
      }),
    );
    const root = await open();

    expect(valueOf(root, '图片')).toBe('2 处 · 未识别 2');
    expect(root.textContent).not.toContain('图片识别模型');
    expect(root.textContent).not.toContain('图片识别花费');
    expect(root.querySelector('.document-drawer__warnings')?.textContent?.trim()).toBe(
      '图片识别不可用：未允许外发',
    );
  });

  it('leaves out the parse report when it has nothing to show', async () => {
    vi.mocked(getDocument).mockResolvedValue(detail({ parse_report: { warnings: [] } }));
    const root = await open();
    expect(root.textContent).not.toContain('解析报告');
  });

  it('leaves out the parse report when no figures were found and nothing else is there', async () => {
    vi.mocked(getDocument).mockResolvedValue(
      detail({ parse_report: { figures: { found: 0, content: 0 } } }),
    );
    const root = await open();
    expect(root.textContent).not.toContain('解析报告');
  });

  it('lists paragraphs with their title path and pages', async () => {
    vi.mocked(listParagraphs).mockResolvedValue(
      page([
        paragraph('p1', { title_path: ['第一章', '总则'], page_start: 1, page_end: 2 }),
        paragraph('p2', { page_start: 3, page_end: 3 }),
      ]),
    );
    const root = await open();

    expect(listParagraphs).toHaveBeenCalledWith('kb1', 'd1', undefined);
    expect(root.textContent).toContain('第一章 / 总则');
    expect(root.textContent).toContain('第 1–2 页');
    expect(root.textContent).toContain('第 3 页');
    expect(root.textContent).toContain('共 2 条');
  });

  describe('long paragraphs', () => {
    let spies: MockInstance[] = [];

    afterEach(() => {
      spies.forEach((spy) => spy.mockRestore());
      spies = [];
    });

    it('fold behind an expand toggle', async () => {
      spies = [
        vi.spyOn(Element.prototype, 'scrollHeight', 'get').mockReturnValue(500),
        vi.spyOn(Element.prototype, 'clientHeight', 'get').mockReturnValue(132),
      ];
      const root = await open();

      const toggle = findByText('展开', 'button', root);
      expect(root.querySelector('.paragraph-item__content.is-folded')).not.toBeNull();
      toggle?.click();
      await flush();
      expect(root.querySelector('.paragraph-item__content.is-folded')).toBeNull();
      expect(findByText('收起', 'button', root)).toBeDefined();
    });

    it('show no toggle when they fit', async () => {
      const root = await open();
      expect(findByText('展开', 'button', root)).toBeUndefined();
    });
  });

  it('shows the error text when the document cannot be loaded', async () => {
    vi.mocked(getDocument).mockRejectedValue(
      new ProblemDetailError({
        type: 'about:blank',
        title: 'Not Found',
        status: 404,
        code: 'DOCUMENT_NOT_FOUND',
      }),
    );
    mount(DocumentDrawer, { kbId: 'kb1', documentId: 'd1', modelValue: true });
    await vi.waitFor(() => expect(drawer()?.textContent).toContain('文档不存在'));

    vi.mocked(getDocument).mockResolvedValue(detail());
    findByText('重试', 'button', drawer())?.click();
    await vi.waitFor(() => expect(drawer()?.textContent).toContain('员工手册.pdf'));
  });
});
