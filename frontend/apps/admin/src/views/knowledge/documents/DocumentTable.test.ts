import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  type DocumentDetailOut,
  type DocumentOut,
  getDocument,
  reindexDocument,
} from '@/api/knowledgeDocuments';
import { useCursorList } from '@/composables/useCursorList';
import { setI18nLocale } from '@/plugins/i18n';
import { findByText, flush, menuItemOf, mount, probeTableColumns, unmountAll } from '@/testing';
import DocumentTable from './DocumentTable.vue';

vi.mock('@/api/knowledgeDocuments', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/knowledgeDocuments')>()),
  reindexDocument: vi.fn(),
  getDocument: vi.fn(),
  setDocumentEnabled: vi.fn(),
  retryDocument: vi.fn(),
  deleteDocument: vi.fn(),
}));

const NOISY = ['figures_not_described:3', 'ocr_skipped_pages:3,7', 'pdf_outline_missing'];

function doc(id: string, patch: Partial<DocumentOut> = {}): DocumentOut {
  return {
    id,
    kb_id: 'kb1',
    name: `${id}.pdf`,
    mime_type: 'application/pdf',
    size_bytes: 2048,
    sha256: 'a'.repeat(64),
    status: 'ready',
    stage: null,
    enabled: true,
    active_version: 1,
    build_version: null,
    page_count: 3,
    error_code: null,
    error_detail: null,
    warnings: [],
    source_type: 'file',
    tags: [],
    uploaded_by: 'u-me',
    attempts: 0,
    stage_timings: {},
    created_at: '2026-12-20T08:00:00Z',
    updated_at: '2026-12-20T08:00:00Z',
    ...patch,
  };
}

async function showTable(
  items: DocumentOut[],
  { editable = false, describesFigures = false } = {},
): Promise<HTMLElement[]> {
  const page = { items, next_cursor: null, has_more: false, total: items.length };
  const list = useCursorList(() => Promise.resolve({ ...page, total_capped: false }));
  mount(DocumentTable, { kbId: 'kb1', list, editable, describesFigures });
  await vi.waitFor(() =>
    expect(document.querySelectorAll('.el-table__row')).toHaveLength(items.length),
  );
  return [...document.querySelectorAll<HTMLElement>('.el-table__row')];
}

function icon(row: HTMLElement | undefined): HTMLElement | null | undefined {
  return row?.querySelector<HTMLElement>('.document-warnings');
}

async function hoverLines(
  target: HTMLElement | null | undefined,
  event: Event = new MouseEvent('mouseenter'),
): Promise<string[]> {
  target?.dispatchEvent(event);
  return vi.waitFor(() => {
    const lines = [...document.querySelectorAll('.document-warnings__list li')];
    expect(lines.length).toBeGreaterThan(0);
    return lines.map((line) => line.textContent?.trim() ?? '');
  });
}

async function reparseMessage(row: HTMLElement | undefined): Promise<string> {
  const trigger = findByText('重建', 'button', row);
  trigger?.click();
  await flush();
  menuItemOf(trigger, '重新解析')?.click();
  return vi.waitFor(() => {
    const text = document.querySelector('.el-message-box__message')?.textContent?.trim();
    expect(text).toBeTruthy();
    return text ?? '';
  });
}

describe('DocumentTable', () => {
  beforeEach(() => {
    vi.mocked(reindexDocument).mockReset().mockResolvedValue(doc('d1'));
    vi.mocked(getDocument).mockResolvedValue({
      ...doc('d1'),
      edited_paragraph_count: 0,
      removed_paragraph_count: 0,
    } as DocumentDetailOut);
  });

  afterEach(() => {
    unmountAll();
    setI18nLocale('zh-CN');
  });

  it('renders every column for a row without fields', async () => {
    await showTable([doc('d1')], { editable: true });
    const probe = probeTableColumns();
    expect(probe.failures).toEqual([]);
    expect(probe.probed).toBeGreaterThan(0);
  });

  it('flags only the rows with warnings, next to the status and without words', async () => {
    const [quiet, noisy] = await showTable([doc('d-quiet'), doc('d-noisy', { warnings: NOISY })]);

    expect(icon(quiet)).toBeNull();
    const flag = icon(noisy);
    expect(flag?.closest('.document-table__status')?.textContent?.trim()).toBe('已就绪');
    expect(flag?.getAttribute('aria-label')).toBe('警告');
    expect(flag?.getAttribute('tabindex')).toBe('0');
  });

  it('lists the translated warnings on hover, unknown codes as they are', async () => {
    const [row] = await showTable([doc('d1', { warnings: NOISY })]);
    expect(await hoverLines(icon(row))).toEqual([
      '3 处图片未识别',
      '第 3、7 页未识别',
      'pdf_outline_missing',
    ]);
  });

  it('lists the warnings on keyboard focus too', async () => {
    const [row] = await showTable([doc('d1', { warnings: ['figures_unreadable:1'] })]);
    expect(await hoverLines(icon(row), new FocusEvent('focus'))).toEqual(['1 处图片未取到']);
  });

  it('lists the warnings in English', async () => {
    setI18nLocale('en');
    const [row] = await showTable([doc('d1', { warnings: ['figures_failed:2'] })]);
    expect(await hoverLines(icon(row))).toEqual(['2 images failed recognition']);
  });

  it('mentions the vision model in the re-parse confirmation only when images are described', async () => {
    const [plain] = await showTable([doc('d1')], { editable: true });
    const message = await reparseMessage(plain);
    expect(message).toContain('扫描页会再次发给 OCR 服务');
    expect(message).not.toContain('视觉模型');
    unmountAll();

    const [described] = await showTable([doc('d1')], { editable: true, describesFigures: true });
    expect(await reparseMessage(described)).toBe(
      '会从原文件重新解析 d1.pdf，扫描页会再次发给 OCR 服务，图片会发给视觉模型，可能产生费用；' +
        '模型没换时，已识别过的图片沿用原描述，不再计费。',
    );
  });
});
