import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, type MockInstance, vi } from 'vitest';
import { defineComponent, h, ref } from 'vue';
import { type KnowledgeBaseOut, listDocumentTags } from '@/api/knowledge';
import {
  batchDocuments,
  type DocumentDetailOut,
  type DocumentOut,
  type DocumentStatus,
  getDocument,
  getDocumentDownload,
  listDocuments,
  reindexDocument,
} from '@/api/knowledgeDocuments';
import type { CursorPage } from '@/composables/useCursorList';
import { findByText, flush, menuItemOf, mount, typeInto, unmountAll } from '@/testing';
import { provideDocumentsJump } from '../tabs';
import DocumentsTab from './DocumentsTab.vue';

vi.mock('@/api/knowledgeDocuments', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeDocuments')>()),
  listDocuments: vi.fn(),
  getDocument: vi.fn(),
  batchDocuments: vi.fn(),
  getDocumentDownload: vi.fn(),
  reindexDocument: vi.fn(),
}));

vi.mock('@/api/knowledge', async (original) => ({
  ...(await original<typeof import('@/api/knowledge')>()),
  listDocumentTags: vi.fn(),
}));

const EDITOR = ['view', 'use', 'edit'];

function kb(actions = EDITOR): KnowledgeBaseOut {
  return { id: 'kb1', name: '制度', status: 'active', my_actions: actions } as KnowledgeBaseOut;
}

function doc(id: string, patch: Partial<DocumentOut> = {}): DocumentOut {
  return {
    id,
    kb_id: 'kb1',
    name: `${id}.pdf`,
    status: 'ready',
    stage: null,
    enabled: true,
    size_bytes: 2048,
    tags: [],
    warnings: [],
    source_type: 'file',
    updated_at: '2026-12-20T08:00:00Z',
    ...patch,
  } as DocumentOut;
}

function page<T>(items: T[]): CursorPage<T> {
  return { items, next_cursor: null, has_more: false, total: items.length, total_capped: false };
}

function rows(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>('.document-table .el-table__row')];
}

async function select(...indexes: number[]): Promise<void> {
  for (const index of indexes) {
    rows()[index]?.querySelector<HTMLInputElement>('.el-checkbox__original')?.click();
  }
  await flush();
}

function batchBar(): HTMLElement | null {
  return document.querySelector('.batch-bar');
}

async function pick(label: string, option: string): Promise<void> {
  document
    .querySelector(`[aria-label="${label}"]`)
    ?.closest<HTMLElement>('.el-select__wrapper')
    ?.click();
  await flush();
  const items = [...document.querySelectorAll<HTMLElement>('.el-select-dropdown__item')];
  items.find((item) => item.textContent?.trim() === option)?.click();
  await flush();
}

async function confirmBox(): Promise<string> {
  const box = await vi.waitFor(() => {
    const found = document.querySelector<HTMLElement>('.el-message-box');
    expect(found).not.toBeNull();
    return found as HTMLElement;
  });
  const text = box.querySelector('.el-message-box__message')?.textContent?.trim() ?? '';
  [...box.querySelectorAll<HTMLButtonElement>('.el-message-box__btns button')].at(-1)?.click();
  return text;
}

function detail(edited: number, removed: number): DocumentDetailOut {
  return {
    ...doc('d1'),
    edited_paragraph_count: edited,
    removed_paragraph_count: removed,
  } as DocumentDetailOut;
}

async function reindexFromRow(command: string): Promise<void> {
  const trigger = findByText('重建', 'button', rows()[0]);
  trigger?.click();
  await flush();
  menuItemOf(trigger, command)?.click();
}

function problem(code: string, title: string, status = 409): ProblemDetailError {
  return new ProblemDetailError({ type: 'about:blank', title, status, code });
}

describe('DocumentsTab administration', () => {
  let anchorClick: MockInstance;

  beforeEach(() => {
    vi.mocked(listDocuments)
      .mockReset()
      .mockResolvedValue(page([doc('d1'), doc('d2')]));
    vi.mocked(listDocumentTags)
      .mockReset()
      .mockResolvedValue([
        { tag: '合同', count: 3 },
        { tag: '制度', count: 1 },
      ]);
    vi.mocked(batchDocuments)
      .mockReset()
      .mockResolvedValue({ succeeded: ['d1', 'd2'], failed: [] });
    vi.mocked(getDocument).mockReset().mockResolvedValue(detail(0, 0));
    vi.mocked(reindexDocument).mockReset().mockResolvedValue(doc('d1'));
    anchorClick = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
  });

  afterEach(() => {
    unmountAll();
    anchorClick.mockRestore();
  });

  it('filters by tags from the knowledge base, by source and by validity', async () => {
    mount(DocumentsTab, { kb: kb() });
    await flush();
    expect(listDocumentTags).toHaveBeenCalledWith('kb1', expect.any(AbortSignal));

    await pick('标签', '合同3');
    await pick('来源', '问答');
    await pick('有效期', '已过期');
    expect(listDocuments).toHaveBeenLastCalledWith('kb1', {
      status: undefined,
      q: undefined,
      tags: ['合同'],
      source_type: 'faq',
      expired: true,
      cursor: undefined,
    });
    await pick('有效期', '未过期');
    expect(vi.mocked(listDocuments).mock.lastCall?.[1]).toMatchObject({ expired: false });
  });

  it('applies the status the page header asked for', async () => {
    const pendingStatus = ref<DocumentStatus | null>('failed');
    const Host = defineComponent({
      setup() {
        provideDocumentsJump({ pendingStatus });
        return () => h(DocumentsTab, { kb: kb() });
      },
    });
    mount(Host, {});
    await flush();
    expect(vi.mocked(listDocuments).mock.lastCall?.[1]).toMatchObject({ status: 'failed' });
    expect(pendingStatus.value).toBeNull();
  });

  it('enables the selection in one batch and keeps only what was not processed', async () => {
    vi.mocked(listDocuments).mockResolvedValue(
      page([doc('d1'), doc('d2', { status: 'processing' }), doc('d3')]),
    );
    vi.mocked(batchDocuments).mockResolvedValue({
      succeeded: ['d1'],
      failed: [{ document_id: 'd2', code: 'DOCUMENT_STATE_CONFLICT' }],
    });
    mount(DocumentsTab, { kb: kb() });
    await flush();
    await select(0, 1);
    expect(batchBar()?.textContent).toContain('已选 2 个');
    expect(findByText('上传')).toBeUndefined();

    findByText('启用', 'button', batchBar() ?? undefined)?.click();
    await vi.waitFor(() =>
      expect(batchDocuments).toHaveBeenCalledWith('kb1', {
        document_ids: ['d1', 'd2'],
        action: 'enable',
      }),
    );
    await vi.waitFor(() => expect(batchBar()?.textContent).toContain('已选 1 个'));
    expect(document.body.textContent).toContain('已处理 1 个');
    const failed = batchBar()?.querySelector<HTMLElement>('.batch-bar__failed');
    expect(failed?.textContent?.trim()).toBe('1 个未处理');
    failed?.dispatchEvent(new MouseEvent('mouseenter'));
    await vi.waitFor(() =>
      expect(document.querySelector('.batch-bar__failure')?.textContent?.trim()).toBe(
        'd2.pdf：文档当前的状态不允许这个操作',
      ),
    );

    await select(2);
    expect(batchBar()?.querySelector('.batch-bar__failed')).toBeNull();
  });

  it('deletes the selection after confirming how many and that it cannot be undone', async () => {
    mount(DocumentsTab, { kb: kb() });
    await flush();
    await select(0, 1);
    findByText('删除', 'button', batchBar() ?? undefined)?.click();
    expect(await confirmBox()).toBe('选中的 2 个文档会连同段落、分块和向量一起删除，不能恢复。');
    await vi.waitFor(() =>
      expect(batchDocuments).toHaveBeenCalledWith('kb1', {
        document_ids: ['d1', 'd2'],
        action: 'delete',
      }),
    );
    await vi.waitFor(() => expect(batchBar()).toBeNull());
    expect(findByText('上传')).toBeDefined();
  });

  it('adds tags to the selection, refreshes the tag options and names the tag limit', async () => {
    vi.mocked(batchDocuments).mockResolvedValue({
      succeeded: [],
      failed: [{ document_id: 'd2', code: 'DOCUMENT_TAG_INVALID' }],
    });
    mount(DocumentsTab, { kb: kb() });
    await flush();
    await select(1);
    findByText('加标签', 'button', batchBar() ?? undefined)?.click();
    await flush();
    const box = document.querySelector<HTMLInputElement>('input[name="batch_tags"]');
    typeInto(box as HTMLInputElement, '重要');
    box?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    await flush();
    findByText('确定', 'button', document.querySelector('.el-dialog') ?? undefined)?.click();

    await vi.waitFor(() =>
      expect(batchDocuments).toHaveBeenCalledWith('kb1', {
        document_ids: ['d2'],
        action: 'add_tags',
        tags: ['重要'],
      }),
    );
    await vi.waitFor(() => expect(listDocumentTags).toHaveBeenCalledTimes(2));
    await vi.waitFor(() => expect(batchBar()?.querySelector('.batch-bar__failed')).not.toBeNull());
    batchBar()?.querySelector('.batch-bar__failed')?.dispatchEvent(new MouseEvent('mouseenter'));
    await vi.waitFor(() =>
      expect(document.querySelector('.batch-bar__failure')?.textContent?.trim()).toBe(
        'd2.pdf：标签会超过 20 个',
      ),
    );
  });

  it('shows why a whole batch was refused and keeps the selection', async () => {
    vi.mocked(batchDocuments).mockRejectedValue(problem('KNOWLEDGE_BASE_DELETING', 'deleting'));
    mount(DocumentsTab, { kb: kb() });
    await flush();
    await select(0);
    findByText('停用', 'button', batchBar() ?? undefined)?.click();
    await vi.waitFor(() =>
      expect(document.querySelector('.el-message')?.textContent).toContain('知识库正在删除'),
    );
    expect(batchBar()?.textContent).toContain('已选 1 个');
  });

  it('lets viewers download but not select', async () => {
    vi.mocked(listDocuments).mockResolvedValue(
      page([doc('d1'), doc('d2', { status: 'deleting' })]),
    );
    vi.mocked(getDocumentDownload).mockResolvedValue({
      url: 'https://storage.example/d1?sig=1',
      filename: 'd1.pdf',
      expires_at: '2099-01-01T00:00:00Z',
    });
    mount(DocumentsTab, { kb: kb(['view']) });
    await flush();
    expect(document.querySelector('.document-table .el-checkbox')).toBeNull();
    const [ready, deleting] = rows();
    expect(findByText('下载', 'button', deleting)).toBeUndefined();

    findByText('下载', 'button', ready)?.click();
    await vi.waitFor(() => expect(anchorClick).toHaveBeenCalledTimes(1));
    expect(getDocumentDownload).toHaveBeenCalledWith('kb1', 'd1');
    const anchor = anchorClick.mock.contexts[0] as HTMLAnchorElement;
    expect(anchor.href).toBe('https://storage.example/d1?sig=1');
    expect(anchor.download).toBe('d1.pdf');

    vi.mocked(getDocumentDownload).mockRejectedValue(problem('DOCUMENT_STATE_CONFLICT', 'x'));
    findByText('下载', 'button', rows()[0])?.click();
    await vi.waitFor(() =>
      expect(document.querySelector('.el-message')?.textContent).toContain(
        '文档当前的状态不允许这个操作',
      ),
    );
  });

  it('names the hand edits that a rebuild may overwrite', async () => {
    vi.mocked(getDocument).mockResolvedValue(detail(2, 1));
    mount(DocumentsTab, { kb: kb() });
    await flush();

    await reindexFromRow('重新分块');
    expect(await confirmBox()).toBe(
      '会重新分块 d1.pdf；手工修改过的 3 段，源文件里对应内容变了的会被覆盖。',
    );
    await vi.waitFor(() => expect(reindexDocument).toHaveBeenCalledWith('kb1', 'd1', false));

    await reindexFromRow('重新解析');
    expect(await confirmBox()).toBe(
      '会从原文件重新解析 d1.pdf，扫描页会再次发给 OCR 服务，可能产生费用。' +
        '手工修改过的 3 段，源文件里对应内容变了的会被覆盖。',
    );
    await vi.waitFor(() => expect(reindexDocument).toHaveBeenCalledWith('kb1', 'd1', true));
  });

  it('re-chunks right away when nothing was edited by hand', async () => {
    mount(DocumentsTab, { kb: kb() });
    await flush();
    await reindexFromRow('重新分块');
    await vi.waitFor(() => expect(reindexDocument).toHaveBeenCalledWith('kb1', 'd1', false));
    expect(document.querySelector('.el-message-box')).toBeNull();
    expect(getDocument).toHaveBeenCalledWith('kb1', 'd1');
  });
});
