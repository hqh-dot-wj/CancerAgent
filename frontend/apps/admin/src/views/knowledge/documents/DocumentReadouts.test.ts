import { afterEach, beforeEach, describe, expect, it, type MockInstance, vi } from 'vitest';
import { resolveUserNames } from '@/api/directory';
import { getKbUsage, type KbUsageOut } from '@/api/knowledge';
import {
  type ChunkOut,
  type DocumentDetailOut,
  getDocument,
  getDocumentDownload,
  listChunks,
  listParagraphs,
  type ParagraphOut,
} from '@/api/knowledgeDocuments';
import type { CursorPage } from '@/composables/useCursorList';
import { resetUserNames } from '@/composables/useUserNames';
import { findByText, flush, ME_ID, mount, unmountAll } from '@/testing';
import DocumentDrawer from './DocumentDrawer.vue';

vi.mock('@/api/knowledgeDocuments', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeDocuments')>()),
  getDocument: vi.fn(),
  listParagraphs: vi.fn(),
  listChunks: vi.fn(),
  getDocumentDownload: vi.fn(),
}));

vi.mock('@/api/knowledge', async (original) => ({
  ...(await original<typeof import('@/api/knowledge')>()),
  getKbUsage: vi.fn(),
}));

vi.mock('@/api/directory', () => ({ USER_NAMES_BATCH_MAX: 100, resolveUserNames: vi.fn() }));

const STARTED = '2026-12-20T08:00:00Z';

function detail(patch: Partial<DocumentDetailOut> = {}): DocumentDetailOut {
  return {
    id: 'd1',
    kb_id: 'kb1',
    name: '员工手册.pdf',
    sha256: 'a'.repeat(64),
    status: 'ready',
    stage: null,
    active_version: 1,
    uploaded_by: 'u-alice',
    attempts: 0,
    stage_timings: {},
    parse_report: {},
    paragraph_count: 12,
    chunk_count: 30,
    question_count: 5,
    edited_paragraph_count: 0,
    added_paragraph_count: 0,
    removed_paragraph_count: 0,
    ...patch,
  } as DocumentDetailOut;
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

function usage(rows: [string, number][]): KbUsageOut {
  const byPurpose = rows.map(([purpose, cost]) => ({ purpose, cost_cny: cost, calls: 2 }));
  return { cost_cny: 1, by_purpose: byPurpose } as unknown as KbUsageOut;
}

function squash(element: Element | null | undefined): string {
  return element?.textContent?.replace(/\s+/g, '') ?? '';
}

async function open(): Promise<HTMLElement> {
  mount(DocumentDrawer, { kbId: 'kb1', documentId: 'd1', modelValue: true });
  await vi.waitFor(() => expect(document.querySelector('.document-readouts')).not.toBeNull());
  await flush();
  return document.querySelector('.el-drawer') as HTMLElement;
}

describe('DocumentDrawer readouts', () => {
  let anchorClick: MockInstance;

  beforeEach(() => {
    vi.mocked(getDocument).mockReset().mockResolvedValue(detail());
    vi.mocked(listParagraphs)
      .mockReset()
      .mockResolvedValue(page([paragraph('p1')]));
    vi.mocked(getKbUsage).mockReset().mockResolvedValue(usage([]));
    vi.mocked(resolveUserNames).mockResolvedValue([
      { id: 'u-alice', display_name: '爱丽丝', username: 'alice', status: 'active' },
    ]);
    anchorClick = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
  });

  afterEach(() => {
    unmountAll();
    resetUserNames();
    anchorClick.mockRestore();
  });

  it('shows the counts, the processing time and each stage, with reruns', async () => {
    vi.mocked(getDocument).mockResolvedValue(
      detail({
        build_started_at: STARTED,
        ready_at: '2026-12-20T08:01:15Z',
        stage_timings: {
          embed: { ms: 4000, runs: 1 },
          parse: { ms: 12_345, runs: 2 },
          ocr: { ms: null, runs: 1, started_at: STARTED },
        },
      }),
    );
    const root = await open();

    const readings = [...root.querySelectorAll('.document-readouts__reading')].map(squash);
    expect(readings).toEqual(['段落12', '分块30', '关联问题5', '处理耗时1分15秒']);
    const stages = [...root.querySelectorAll('.stage-timings__item')].map(squash);
    expect(stages).toEqual(['解析12.3秒×2', 'OCR进行中', '向量化4秒']);
  });

  it('leaves out the processing time and stages while nothing has been timed', async () => {
    const root = await open();
    expect(root.textContent).not.toContain('处理耗时');
    expect(root.querySelector('.stage-timings')).toBeNull();
  });

  it('lists the cost by purpose except OCR and image recognition, which the report shows', async () => {
    vi.mocked(getKbUsage).mockResolvedValue(
      usage([
        ['ingest_embed', 0.01],
        ['ocr', 0.3],
        ['question_generate', 0.02],
      ]),
    );
    const root = await open();

    expect(getKbUsage).toHaveBeenCalledWith(
      'kb1',
      { days: 90, document_id: 'd1' },
      expect.any(AbortSignal),
    );
    const cost = root.querySelector('.kb-usage');
    expect(squash(cost)).toBe('近90天花费0.03元');
    cost?.dispatchEvent(new MouseEvent('mouseenter'));
    const lines = await vi.waitFor(() => {
      const found = [...document.querySelectorAll('.kb-usage__row')];
      expect(found).toHaveLength(2);
      return found.map(squash);
    });
    expect(lines).toEqual(['生成问法0.02元2次', '入库向量化0.01元2次']);
  });

  it('shows no cost when only OCR was spent', async () => {
    vi.mocked(getKbUsage).mockResolvedValue(usage([['ocr', 0.3]]));
    const root = await open();
    expect(root.querySelector('.kb-usage')).toBeNull();
  });

  it('names the uploader, says 我 for myself and counts retries', async () => {
    vi.mocked(getDocument).mockResolvedValue(detail({ attempts: 2 }));
    let root = await open();
    await vi.waitFor(() => expect(root.textContent).toContain('爱丽丝'));
    expect(root.querySelector('.el-drawer__header')?.textContent).toContain('重试 2 次');
    unmountAll();

    vi.mocked(getDocument).mockResolvedValue(detail({ uploaded_by: ME_ID }));
    root = await open();
    const label = findByText('上传人', '.el-descriptions__label', root);
    expect(label?.nextElementSibling?.textContent?.trim()).toBe('我');
    expect(root.textContent).not.toContain('重试');
  });

  it('downloads the original file from the header, when there is one', async () => {
    vi.mocked(getDocumentDownload).mockResolvedValue({
      url: 'https://storage.example/d1',
      filename: '员工手册.pdf',
      expires_at: '2099-01-01T00:00:00Z',
    });
    let root = await open();
    findByText('下载', 'button', root.querySelector('.el-drawer__header') ?? undefined)?.click();
    await vi.waitFor(() => expect(anchorClick).toHaveBeenCalledTimes(1));
    expect(getDocumentDownload).toHaveBeenCalledWith('kb1', 'd1');
    unmountAll();

    vi.mocked(getDocument).mockResolvedValue(detail({ status: 'uploading' }));
    root = await open();
    expect(findByText('下载', 'button', root)).toBeUndefined();
  });

  it('marks hand edits, shows tokens and lists the chunks of a paragraph on demand', async () => {
    vi.mocked(listParagraphs).mockResolvedValue(
      page([
        paragraph('p1', { origin: 'edited', token_count: 120 }),
        paragraph('p2', { origin: 'added' }),
        paragraph('p3'),
      ]),
    );
    const chunks: ChunkOut[] = [
      {
        id: 'c1',
        paragraph_id: 'p1',
        position: 0,
        source_type: 0,
        content: '正文分块',
        enabled: true,
      },
      {
        id: 'c2',
        paragraph_id: 'p1',
        position: 1,
        source_type: 1,
        content: '怎么报销',
        enabled: false,
      },
    ];
    vi.mocked(listChunks).mockResolvedValue(page(chunks));
    const root = await open();

    const items = [...root.querySelectorAll<HTMLElement>('.paragraph-item')];
    expect(items.map((item) => item.querySelector('.el-tag')?.textContent?.trim())).toEqual([
      '已修改',
      '手工添加',
      undefined,
    ]);
    expect(items[0]?.textContent).toContain('120 token');
    expect(listChunks).not.toHaveBeenCalled();

    findByText('分块', 'button', items[0])?.click();
    await vi.waitFor(() => expect(items[0]?.querySelectorAll('.chunk-list__item')).toHaveLength(2));
    expect(listChunks).toHaveBeenCalledWith('kb1', 'd1', { paragraph_id: 'p1', cursor: undefined });
    const [body, question] = [...(items[0]?.querySelectorAll('.chunk-list__item') ?? [])];
    expect(squash(body)).toBe('正文正文分块');
    expect(squash(question)).toBe('关联问题怎么报销');
    expect(question?.classList.contains('is-disabled')).toBe(true);

    findByText('分块', 'button', items[0])?.click();
    await flush();
    expect(items[0]?.querySelector('.chunk-list')).toBeNull();
  });

  it('shows what cleaning removed in the parse report, the removed lines on hover', async () => {
    vi.mocked(getDocument).mockResolvedValue(
      detail({
        parse_report: {
          cleaning: {
            chars_in: 900,
            chars_removed: 350,
            page_edges: 0,
            watermarks: 6,
            boilerplate: 0,
          },
          warnings: ['noise_high:39'],
        },
      }),
    );
    const root = await open();
    const cell = root.querySelector<HTMLElement>('.document-report__explained');
    expect(cell?.textContent?.trim()).toBe('350 字');
    expect(root.querySelector('.document-drawer__warnings')?.textContent?.trim()).toBe(
      '清洗去除了 39% 的文字',
    );
    cell?.dispatchEvent(new MouseEvent('mouseenter'));
    await vi.waitFor(() => expect(document.body.textContent).toContain('水印 6 行'));
  });

  it('says so when a paragraph has no chunks', async () => {
    vi.mocked(listChunks).mockResolvedValue(page([]));
    const root = await open();
    findByText('分块', 'button', root.querySelector('.paragraph-item') ?? undefined)?.click();
    await vi.waitFor(() => expect(root.textContent).toContain('暂无分块'));
  });
});
