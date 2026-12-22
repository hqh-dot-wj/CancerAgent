import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { defineComponent, h, nextTick, ref } from 'vue';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import {
  completeUpload,
  createUpload,
  deleteDocument,
  type DocumentDetailOut,
  type DocumentOut,
  fileSha256,
  getDocument,
  listDocuments,
  listParagraphs,
  reindexDocument,
  retryDocument,
  Sha256UnavailableError,
  StorageUploadError,
  uploadToStorage,
} from '@/api/knowledgeDocuments';
import type { CursorPage } from '@/composables/useCursorList';
import { findByText, flush, menuItemOf, mount, probeTableColumns, unmountAll } from '@/testing';
import { type KnowledgeTab, provideActiveTab } from '../tabs';
import DocumentsTab from './DocumentsTab.vue';
import { POLL_MS } from './useDocumentList';

vi.mock('@/api/knowledgeDocuments', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/knowledgeDocuments')>()),
  listDocuments: vi.fn(),
  getDocument: vi.fn(),
  listParagraphs: vi.fn(),
  fileSha256: vi.fn(),
  createUpload: vi.fn(),
  uploadToStorage: vi.fn(),
  completeUpload: vi.fn(),
  retryDocument: vi.fn(),
  reindexDocument: vi.fn(),
  setDocumentEnabled: vi.fn(),
  deleteDocument: vi.fn(),
}));

const EDITOR = ['view', 'use', 'edit'];
const VIEWER = ['view', 'use'];
const EXISTING = '0193f5d2-7c1e-7a00-8000-000000000001';

function kb(
  actions: string[],
  status: KnowledgeBaseOut['status'] = 'active',
  extra: Partial<KnowledgeBaseOut> = {},
): KnowledgeBaseOut {
  return { id: 'kb1', name: '制度', status, my_actions: actions, ...extra } as KnowledgeBaseOut;
}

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

function page<T>(items: T[]): CursorPage<T> {
  return { items, next_cursor: null, has_more: false, total: items.length, total_capped: false };
}

function rows(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>('.document-table .el-table__row')];
}

function rowActions(row: HTMLElement): string[] {
  return [...row.querySelectorAll('.document-actions button')]
    .map((button) => button.textContent?.trim() ?? '')
    .filter((text) => text !== '下载');
}

function queue(): HTMLElement | null {
  return document.querySelector('.upload-queue');
}

function textFile(name = 'notes.txt'): File {
  return new File(['hello'], name, { type: 'text/plain' });
}

function pick(root: HTMLElement, files: File[]): void {
  const input = root.querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) {
    throw new Error('no file picker');
  }
  Object.defineProperty(input, 'files', { configurable: true, value: files });
  input.dispatchEvent(new Event('change'));
}

function setVisibility(state: DocumentVisibilityState): void {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
  document.dispatchEvent(new Event('visibilitychange'));
}

describe('DocumentsTab', () => {
  beforeEach(() => {
    vi.mocked(listDocuments)
      .mockReset()
      .mockResolvedValue(page([doc('d-ready')]));
    vi.mocked(getDocument)
      .mockReset()
      .mockResolvedValue({
        ...doc(EXISTING),
        parse_report: {},
        paragraph_count: 0,
        chunk_count: 0,
      } as DocumentDetailOut);
    vi.mocked(listParagraphs).mockReset().mockResolvedValue(page([]));
    vi.mocked(fileSha256).mockReset().mockResolvedValue('f'.repeat(64));
    vi.mocked(createUpload)
      .mockReset()
      .mockResolvedValue({
        document: doc('d-new', { status: 'uploading' }),
        upload: { url: 'https://storage.example', fields: {}, expires_at: '2099-01-01T00:00:00Z' },
      });
    vi.mocked(uploadToStorage).mockReset().mockResolvedValue();
    vi.mocked(completeUpload)
      .mockReset()
      .mockResolvedValue(doc('d-new', { status: 'processing' }));
    vi.mocked(retryDocument).mockReset().mockResolvedValue(doc('d-failed'));
    vi.mocked(reindexDocument).mockReset().mockResolvedValue(doc('d-ready'));
    vi.mocked(deleteDocument).mockReset().mockResolvedValue();
  });

  afterEach(() => {
    unmountAll();
    vi.useRealTimers();
    setVisibility('visible');
  });

  it('offers upload only to editors of a knowledge base that is not being deleted', async () => {
    mount(DocumentsTab, { kb: kb(VIEWER) });
    await flush();
    expect(findByText('上传')).toBeUndefined();
    expect(document.querySelector('input[type="file"]')).toBeNull();
    unmountAll();

    mount(DocumentsTab, { kb: kb(EDITOR, 'deleting') });
    await flush();
    expect(findByText('上传')).toBeUndefined();
    unmountAll();

    const { root } = mount(DocumentsTab, { kb: kb(EDITOR) });
    await flush();
    expect(findByText('上传')).toBeDefined();
    const picker = root.querySelector('input[type="file"]');
    expect(picker?.hasAttribute('multiple')).toBe(true);
    expect(picker?.getAttribute('accept')?.split(',')).toEqual(
      expect.arrayContaining(['.pdf', '.docx', '.txt']),
    );
  });

  it('renders every column for a row without fields', async () => {
    mount(DocumentsTab, { kb: kb(EDITOR) });
    await flush();
    const probe = probeTableColumns();
    expect(probe.failures).toEqual([]);
    expect(probe.probed).toBeGreaterThan(0);
  });

  it('shows statuses with stages and sizes, and hides row actions from viewers', async () => {
    vi.mocked(listDocuments).mockResolvedValue(
      page([
        doc('d-processing', { status: 'processing', stage: 'ocr', size_bytes: 3 * 1024 * 1024 }),
        doc('d-ready', { enabled: false }),
      ]),
    );
    mount(DocumentsTab, { kb: kb(VIEWER) });
    await flush();

    const [processing, ready] = rows();
    expect(processing?.textContent).toContain('处理中 · OCR');
    expect(processing?.textContent).toContain('3.0 MB');
    expect(ready?.textContent).toContain('已就绪');
    expect(ready?.textContent).toContain('停用');
    expect(document.querySelector('.el-switch')).toBeNull();
    expect(rows().map(rowActions)).toEqual([[], []]);
  });

  it('offers the row actions that fit each status', async () => {
    vi.mocked(listDocuments).mockResolvedValue(
      page([
        doc('d-failed', { status: 'failed', stage: 'ocr', error_code: 'OCR_FAILED' }),
        doc('d-ready'),
        doc('d-processing', { status: 'processing', stage: 'embed' }),
        doc('d-deleting', { status: 'deleting' }),
      ]),
    );
    mount(DocumentsTab, { kb: kb(EDITOR) });
    await flush();

    expect(rows().map(rowActions)).toEqual([['重试', '删除'], ['重建', '删除'], ['删除'], []]);
    const locked = rows().map((row) =>
      row.querySelector('.el-switch')?.classList.contains('is-disabled'),
    );
    expect(locked).toEqual([true, false, true, true]);
  });

  it('retries failed documents and rebuilds ready ones without opening them', async () => {
    vi.mocked(listDocuments).mockResolvedValue(
      page([doc('d-failed', { status: 'failed', stage: 'parse' }), doc('d-ready')]),
    );
    const onChanged = vi.fn();
    mount(DocumentsTab, { kb: kb(EDITOR, 'active', { figure_mode: 'describe' }), onChanged });
    await flush();

    findByText('重试', 'button', rows()[0])?.click();
    await vi.waitFor(() => expect(retryDocument).toHaveBeenCalledWith('kb1', 'd-failed'));

    const trigger = findByText('重建', 'button', rows()[1]);
    trigger?.click();
    await flush();
    menuItemOf(trigger, '重新解析')?.click();
    // 重新解析可能再次调用 OCR、产生费用：先确认；库开了图片理解，还要提到视觉模型
    const box = await vi.waitFor(() => {
      const found = document.querySelector<HTMLElement>('.el-message-box');
      expect(found?.textContent).toContain('可能产生费用');
      expect(found?.textContent).toContain('图片会发给视觉模型');
      return found as HTMLElement;
    });
    expect(reindexDocument).not.toHaveBeenCalled();
    [...box.querySelectorAll<HTMLButtonElement>('.el-message-box__btns button')].at(-1)?.click();
    await vi.waitFor(() => expect(reindexDocument).toHaveBeenCalledWith('kb1', 'd-ready', true));
    expect(onChanged).toHaveBeenCalled();
    expect(document.querySelector('.el-drawer')).toBeNull();
  });

  it('deletes a document after confirming what will be lost', async () => {
    mount(DocumentsTab, { kb: kb(EDITOR) });
    await flush();
    findByText('删除', 'button', rows()[0])?.click();

    const box = await vi.waitFor(() => {
      const found = document.querySelector<HTMLElement>('.el-message-box');
      expect(found).not.toBeNull();
      return found as HTMLElement;
    });
    expect(box.textContent).toContain('删除后，d-ready.pdf 的段落、分块和向量都会清除，不能恢复。');
    [...box.querySelectorAll<HTMLButtonElement>('.el-message-box__btns button')].at(-1)?.click();
    await vi.waitFor(() => expect(deleteDocument).toHaveBeenCalledWith('kb1', 'd-ready'));
  });

  it('opens the detail drawer from a row', async () => {
    mount(DocumentsTab, { kb: kb(VIEWER) });
    await flush();
    rows()[0]?.querySelector('td')?.click();
    await vi.waitFor(() =>
      expect(getDocument).toHaveBeenCalledWith('kb1', 'd-ready', expect.any(AbortSignal)),
    );
  });

  it('uploads picked files, refreshes the table and tells the detail page', async () => {
    const onChanged = vi.fn();
    const { root } = mount(DocumentsTab, { kb: kb(EDITOR), onChanged });
    await flush();
    const loads = vi.mocked(listDocuments).mock.calls.length;

    pick(root, [textFile()]);
    await vi.waitFor(() => expect(queue()?.textContent).toContain('已提交'));
    expect(queue()?.textContent).toContain('notes.txt');
    expect(completeUpload).toHaveBeenCalledWith('kb1', 'd-new');
    expect(vi.mocked(listDocuments).mock.calls.length).toBeGreaterThan(loads);
    expect(onChanged).toHaveBeenCalled();
  });

  it('marks duplicates as existing and opens the document that is already there', async () => {
    vi.mocked(createUpload).mockRejectedValue(
      new ProblemDetailError({
        type: 'about:blank',
        title: 'Conflict',
        status: 409,
        code: 'DOCUMENT_DUPLICATE',
        detail: `已有文档 ${EXISTING}`,
      }),
    );
    const { root } = mount(DocumentsTab, { kb: kb(EDITOR) });
    await flush();

    pick(root, [textFile()]);
    await vi.waitFor(() => expect(queue()?.textContent).toContain('已存在'));
    const box = queue() ?? undefined;
    expect(findByText('重试', 'button', box)).toBeUndefined();
    findByText('查看', 'button', box)?.click();
    await vi.waitFor(() =>
      expect(getDocument).toHaveBeenCalledWith('kb1', EXISTING, expect.any(AbortSignal)),
    );
  });

  it('shows why an upload failed and retries the ones worth retrying', async () => {
    vi.mocked(uploadToStorage).mockRejectedValueOnce(new StorageUploadError(403));
    const { root } = mount(DocumentsTab, { kb: kb(EDITOR) });
    await flush();

    pick(root, [textFile(), textFile('setup.exe')]);
    await vi.waitFor(() => expect(queue()?.textContent).toContain('存储拒绝了上传（403）'));
    expect(queue()?.textContent).toContain('不支持的文件类型');

    const [rejected, unsupported] = [
      ...document.querySelectorAll<HTMLElement>('.upload-queue__item'),
    ];
    expect(findByText('重试', 'button', unsupported)).toBeUndefined();
    findByText('重试', 'button', rejected)?.click();
    await vi.waitFor(() => expect(rejected?.textContent).toContain('已提交'));

    unsupported?.querySelector<HTMLButtonElement>('button[aria-label="移除"]')?.click();
    await flush();
    expect(queue()?.textContent).not.toContain('setup.exe');
  });

  it('explains that fingerprints need HTTPS when crypto.subtle is missing', async () => {
    vi.mocked(fileSha256).mockRejectedValue(new Sha256UnavailableError());
    const { root } = mount(DocumentsTab, { kb: kb(EDITOR) });
    await flush();
    pick(root, [textFile()]);
    await vi.waitFor(() =>
      expect(queue()?.textContent).toContain('当前地址不支持计算文件指纹，请用 HTTPS 访问'),
    );
  });

  it('accepts files dropped onto the table only from editors', async () => {
    const drop = (): Event => {
      const event = new Event('drop', { bubbles: true, cancelable: true });
      Object.defineProperty(event, 'dataTransfer', {
        value: { types: ['Files'], files: [textFile()] },
      });
      document.querySelector('.file-drop-zone')?.dispatchEvent(event);
      return event;
    };
    mount(DocumentsTab, { kb: kb(VIEWER) });
    await flush();
    expect(drop().defaultPrevented).toBe(false);
    unmountAll();

    mount(DocumentsTab, { kb: kb(EDITOR) });
    await flush();
    expect(drop().defaultPrevented).toBe(true);
    await vi.waitFor(() => expect(createUpload).toHaveBeenCalledTimes(1));
  });

  describe('polling', () => {
    beforeEach(() => {
      vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    });

    it('reloads the page while rows are changing and stops once all are final', async () => {
      vi.mocked(listDocuments)
        .mockResolvedValueOnce(page([doc('d1', { status: 'processing', stage: 'parse' })]))
        .mockResolvedValueOnce(page([doc('d1', { status: 'processing', stage: 'embed' })]))
        .mockResolvedValue(page([doc('d1')]));
      const onChanged = vi.fn();
      mount(DocumentsTab, { kb: kb(VIEWER), onChanged });
      await flush();
      expect(listDocuments).toHaveBeenCalledTimes(1);

      await vi.advanceTimersByTimeAsync(POLL_MS - 1);
      expect(listDocuments).toHaveBeenCalledTimes(1);
      await vi.advanceTimersByTimeAsync(1);
      await flush();
      expect(listDocuments).toHaveBeenCalledTimes(2);
      expect(onChanged).not.toHaveBeenCalled();

      await vi.advanceTimersByTimeAsync(POLL_MS);
      await flush();
      expect(listDocuments).toHaveBeenCalledTimes(3);
      expect(onChanged).toHaveBeenCalledTimes(1);

      await vi.advanceTimersByTimeAsync(POLL_MS * 3);
      expect(listDocuments).toHaveBeenCalledTimes(3);
    });

    it('refreshes quietly: a failed poll keeps the rows and shows no error', async () => {
      vi.mocked(listDocuments)
        .mockResolvedValueOnce(page([doc('d1', { status: 'processing', stage: 'parse' })]))
        .mockRejectedValueOnce(new TypeError('offline'));
      mount(DocumentsTab, { kb: kb(VIEWER) });
      await flush();

      await vi.advanceTimersByTimeAsync(POLL_MS);
      await flush();
      expect(listDocuments).toHaveBeenCalledTimes(2);
      expect(rows()).toHaveLength(1);
      expect(document.body.textContent).not.toContain('加载失败');
    });

    it('does not poll a page where every row is final', async () => {
      mount(DocumentsTab, { kb: kb(VIEWER) });
      await flush();
      await vi.advanceTimersByTimeAsync(POLL_MS * 2);
      expect(listDocuments).toHaveBeenCalledTimes(1);
    });

    it('pauses while the browser tab is hidden', async () => {
      vi.mocked(listDocuments).mockResolvedValue(page([doc('d1', { status: 'uploading' })]));
      mount(DocumentsTab, { kb: kb(VIEWER) });
      await flush();

      setVisibility('hidden');
      await vi.advanceTimersByTimeAsync(POLL_MS * 2);
      expect(listDocuments).toHaveBeenCalledTimes(1);
      setVisibility('visible');
      await flush();
      expect(listDocuments).toHaveBeenCalledTimes(2);
    });

    it('pauses while another tab of the detail page is shown', async () => {
      vi.mocked(listDocuments).mockResolvedValue(page([doc('d1', { status: 'deleting' })]));
      const active = ref<KnowledgeTab>('documents');
      const Host = defineComponent({
        setup() {
          provideActiveTab(active);
          return () => h(DocumentsTab, { kb: kb(VIEWER) });
        },
      });
      mount(Host, {});
      await flush();

      active.value = 'eval';
      await nextTick();
      await vi.advanceTimersByTimeAsync(POLL_MS * 2);
      expect(listDocuments).toHaveBeenCalledTimes(1);

      active.value = 'documents';
      await nextTick();
      await vi.advanceTimersByTimeAsync(POLL_MS);
      expect(listDocuments).toHaveBeenCalledTimes(2);
    });
  });
});
