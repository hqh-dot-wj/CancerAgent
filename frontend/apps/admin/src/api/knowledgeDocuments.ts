import type { components, operations } from '@agent-platform/api-client';
import type { CursorPage } from '@/composables/useCursorList';
import { api } from './client';
import { kbPath } from './knowledge';
import { toCursorPage } from './page';

type Schemas = components['schemas'];

/** 文档：stage 只在 processing 时有值；失败时 error_code 是 DocumentErrorCode */
export type DocumentOut = Schemas['DocumentOut'];
/** 详情多了段落数、分块数和 parse_report */
export type DocumentDetailOut = Schemas['DocumentDetailOut'];
export type DocumentStatus = Schemas['DocumentStatus'];
export type DocumentStage = Schemas['DocumentStage'];
export type DocumentSourceType = Schemas['DocumentSourceType'];
export type DocumentUpdateIn = Schemas['DocumentUpdateIn'];
export type FaqItemIn = Schemas['FaqItemIn'];
export type FaqImportIn = Schemas['FaqImportIn'];
export type WebImportIn = Schemas['WebImportIn'];
export type WebRefreshOut = Schemas['WebRefreshOut'];
export type ParagraphOut = Schemas['ParagraphOut'];
/** 段落来源：parsed 源文件、edited 手改过、added 手工新增（重建时手改按源文件是否变了继承） */
export type ParagraphOrigin = Schemas['ParagraphOrigin'];
/** 本次构建里一个阶段的起止、耗时和被认领的次数 */
export type StageTimingOut = Schemas['StageTimingOut'];
export type DocumentBatchAction = Schemas['DocumentBatchAction'];
/** 一次最多 BATCH_DOCUMENTS_MAX 份；加、移除标签要带 tags，set_expires 用 expires_at（null 清除） */
export type DocumentBatchIn = Schemas['DocumentBatchIn'];
/** 单个文档不满足条件时记进 failed（code 如 DOCUMENT_STATE_CONFLICT），不让整批失败 */
export type DocumentBatchOut = Schemas['DocumentBatchOut'];
export type DownloadLinkOut = Schemas['DownloadLinkOut'];
/** 在线版本的分块；source_type 0 是正文，1 是关联问题 */
export type ChunkOut = Schemas['ChunkOut'];
export type ChunkListQuery = { paragraph_id?: string; cursor?: string };
export type UploadCreateIn = Schemas['UploadCreateIn'];
export type UploadCreatedOut = Schemas['UploadCreatedOut'];
/** 预签名表单：把 fields 原样放进表单，再放文件，POST 到 url */
export type UploadTicketOut = Schemas['UploadTicketOut'];

/** 列表查询：status 按状态筛，q 模糊匹配文件名 */
export type DocumentListQuery = NonNullable<
  operations['list_documents_endpoint_api_admin_v1_knowledge_bases__kb_id__documents_get']['parameters']['query']
>;

/** 批量操作一次最多的文档数（后端 BATCH_DOCUMENTS_MAX） */
export const BATCH_DOCUMENTS_MAX = 100;

/**
 * 能上传的扩展名，与后端 app/knowledge/file_types.py 的 UPLOAD_EXTENSIONS 一致，改一边要同步另一边。
 * 用作 <input accept> 和上传前的预检；最终以后端校验为准。
 */
export const UPLOAD_EXTENSIONS: readonly string[] = [
  '.txt',
  '.csv',
  '.tsv',
  '.md',
  '.markdown',
  '.htm',
  '.html',
  '.docx',
  '.xlsx',
  '.pptx',
  '.pdf',
  '.png',
  '.jpg',
  '.jpeg',
  '.bmp',
  '.tif',
  '.tiff',
  '.webp',
];

function documentPath(kbId: string, documentId: string, suffix = ''): string {
  return kbPath(kbId, `/documents/${encodeURIComponent(documentId)}${suffix}`);
}

export async function listDocuments(
  kbId: string,
  query: DocumentListQuery = {},
  signal?: AbortSignal,
): Promise<CursorPage<DocumentOut>> {
  const page = await api.request<Schemas['CursorPage_DocumentOut_']>(kbPath(kbId, '/documents'), {
    query,
    signal,
  });
  return toCursorPage(page);
}

export function getDocument(
  kbId: string,
  documentId: string,
  signal?: AbortSignal,
): Promise<DocumentDetailOut> {
  return api.request<DocumentDetailOut>(documentPath(kbId, documentId), { signal });
}

export async function listParagraphs(
  kbId: string,
  documentId: string,
  cursor?: string,
  signal?: AbortSignal,
): Promise<CursorPage<ParagraphOut>> {
  const page = await api.request<Schemas['CursorPage_ParagraphOut_']>(
    documentPath(kbId, documentId, '/paragraphs'),
    { query: { cursor }, signal },
  );
  return toCursorPage(page);
}

/**
 * 上传第一步，要 edit：登记文档（状态 uploading）并拿预签名表单。
 * 同一个库里已有相同 sha256 的文件时返回 409 DOCUMENT_DUPLICATE，detail 里带已有文档的 id（见 duplicateDocumentId）。
 */
export function createUpload(kbId: string, body: UploadCreateIn): Promise<UploadCreatedOut> {
  return api.request<UploadCreatedOut>(kbPath(kbId, '/documents/uploads'), {
    method: 'POST',
    body,
  });
}

/** 上传最后一步：文件已传到存储，后端核对大小后排队解析 */
export function completeUpload(kbId: string, documentId: string): Promise<DocumentOut> {
  return api.request<DocumentOut>(documentPath(kbId, documentId, '/complete'), { method: 'POST' });
}

/** 失败的文档从失败的那一步重新开始 */
export function retryDocument(kbId: string, documentId: string): Promise<DocumentOut> {
  return api.request<DocumentOut>(documentPath(kbId, documentId, '/retry'), { method: 'POST' });
}

/** 已就绪的文档重建：reparse 为真时从原文件重新解析，否则只重新分块和向量化 */
export function reindexDocument(
  kbId: string,
  documentId: string,
  reparse = false,
): Promise<DocumentOut> {
  return api.request<DocumentOut>(documentPath(kbId, documentId, '/reindex'), {
    method: 'POST',
    body: { reparse },
  });
}

/** 停用的文档不参与检索，分块和向量保留 */
export function setDocumentEnabled(
  kbId: string,
  documentId: string,
  enabled: boolean,
): Promise<DocumentOut> {
  const action = enabled ? '/enable' : '/disable';
  return api.request<DocumentOut>(documentPath(kbId, documentId, action), { method: 'POST' });
}

/** 返回 202，后台清理分块、向量和文件 */
export async function deleteDocument(kbId: string, documentId: string): Promise<void> {
  await api.request<unknown>(documentPath(kbId, documentId), { method: 'DELETE' });
}

/** 在线更新文档标签或过期时间 */
export function updateDocumentMeta(
  kbId: string,
  documentId: string,
  body: DocumentUpdateIn,
): Promise<DocumentOut> {
  return api.request<DocumentOut>(documentPath(kbId, documentId), { method: 'PATCH', body });
}

/** 结构化直导 FAQ 问答表 */
export function importFaq(kbId: string, body: FaqImportIn): Promise<DocumentOut> {
  return api.request<DocumentOut>(kbPath(kbId, '/documents/faq'), { method: 'POST', body });
}

/** 受控抓取外部网页入库 */
export function importWebPage(kbId: string, body: WebImportIn): Promise<DocumentOut> {
  return api.request<DocumentOut>(kbPath(kbId, '/documents/web'), { method: 'POST', body });
}

/** 增量刷新网页来源：内容哈希未变时 changed=false，不重跑解析与向量 */
export function refreshWebDocument(kbId: string, documentId: string): Promise<WebRefreshOut> {
  return api.request<WebRefreshOut>(documentPath(kbId, documentId, '/refresh'), {
    method: 'POST',
  });
}

const UUID_PATTERN = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i;

/** 409 DOCUMENT_DUPLICATE 的 detail 是「已有文档 {id}」：取出 id，取不到时为 undefined */
export function duplicateDocumentId(detail: string | undefined): string | undefined {
  return detail?.match(UUID_PATTERN)?.[0];
}

// ---------------------------------------------------------------- 浏览器端：指纹与直传

/** 当前地址不是安全上下文（HTTPS 或 localhost）时浏览器不提供 crypto.subtle */
export class Sha256UnavailableError extends Error {
  constructor() {
    super('crypto.subtle is unavailable');
    this.name = 'Sha256UnavailableError';
  }
}

const HEX_RADIX = 16;
const BYTE_HEX_WIDTH = 2;

/** 文件的 sha256（小写十六进制）。整份读进内存：上传上限 200 MiB，可以接受 */
export async function fileSha256(file: Blob): Promise<string> {
  const subtle = globalThis.crypto?.subtle;
  if (!subtle) {
    throw new Sha256UnavailableError();
  }
  const digest = await subtle.digest('SHA-256', await file.arrayBuffer());
  return Array.from(new Uint8Array(digest), (byte) =>
    byte.toString(HEX_RADIX).padStart(BYTE_HEX_WIDTH, '0'),
  ).join('');
}

/** 存储拒绝了上传（签名过期、超出大小、跨域未放行等）或网络中断 */
export class StorageUploadError extends Error {
  constructor(readonly status: number) {
    super(`storage upload failed: ${status}`);
    this.name = 'StorageUploadError';
  }
}

export interface StorageUploadOptions {
  /** 已上传的比例，0 到 1 */
  onProgress?: (ratio: number) => void;
  signal?: AbortSignal;
}

const HTTP_OK_MIN = 200;
const HTTP_OK_MAX = 299;

function isSuccess(status: number): boolean {
  return status >= HTTP_OK_MIN && status <= HTTP_OK_MAX;
}

function uploadForm(ticket: UploadTicketOut, file: Blob): FormData {
  const form = new FormData();
  for (const [name, value] of Object.entries(ticket.fields)) {
    form.append(name, String(value));
  }
  // 存储要求 file 是表单的最后一项
  form.append('file', file);
  return form;
}

/**
 * 用预签名表单把文件直传到对象存储（不经过 API）。用 XHR 是为了拿上传进度。
 * 不带 Cookie：存储不认平台的会话，带了反而要求存储的 CORS 放行凭据。
 */
export function uploadToStorage(
  ticket: UploadTicketOut,
  file: Blob,
  options: StorageUploadOptions = {},
): Promise<void> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', ticket.url);
    xhr.withCredentials = false;
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) {
        options.onProgress?.(event.loaded / event.total);
      }
    };
    xhr.onload = () =>
      isSuccess(xhr.status) ? resolve() : reject(new StorageUploadError(xhr.status));
    xhr.onerror = () => reject(new StorageUploadError(0));
    xhr.onabort = () => reject(new DOMException('Upload aborted', 'AbortError'));
    options.signal?.addEventListener('abort', () => xhr.abort(), { once: true });
    xhr.send(uploadForm(ticket, file));
  });
}

/** 要 edit：批量启停、删除、加或移除标签、设有效期 */
export function batchDocuments(kbId: string, body: DocumentBatchIn): Promise<DocumentBatchOut> {
  return api.request<DocumentBatchOut>(kbPath(kbId, '/documents/batch'), {
    method: 'POST',
    body,
  });
}

/** 要 view：原文件的预签名下载地址；上传中、删除中的文档返回 409 DOCUMENT_STATE_CONFLICT */
export function getDocumentDownload(kbId: string, documentId: string): Promise<DownloadLinkOut> {
  return api.request<DownloadLinkOut>(documentPath(kbId, documentId, '/download'));
}

/** 要 view：在线版本的分块，按位置排序；给 paragraph_id 时只看这一段的 */
export async function listChunks(
  kbId: string,
  documentId: string,
  query: ChunkListQuery = {},
  signal?: AbortSignal,
): Promise<CursorPage<ChunkOut>> {
  const page = await api.request<Schemas['CursorPage_ChunkOut_']>(
    documentPath(kbId, documentId, '/chunks'),
    { query, signal },
  );
  return toCursorPage(page);
}
