import { Blob as NodeBlob } from 'node:buffer';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  completeUpload,
  createUpload,
  duplicateDocumentId,
  fileSha256,
  Sha256UnavailableError,
  StorageUploadError,
  uploadToStorage,
  type UploadTicketOut,
} from './knowledgeDocuments';

const EXISTING_ID = '0b9c7a52-6c1e-4c38-9a4e-2f1d5b7e8a10';
/** sha256("abc") */
const ABC_SHA256 = 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad';
const HTTP_CREATED = 201;
const HTTP_NO_CONTENT = 204;
const HTTP_FORBIDDEN = 403;
const HALF = 0.5;

const ticket: UploadTicketOut = {
  url: 'https://files.example.com/agent-platform',
  fields: { key: 'raw/kb/doc/a.pdf', policy: 'p', 'x-amz-signature': 's' },
  expires_at: '2026-12-21T10:00:00Z',
};

/** 记下表单、按给定状态码收尾的假 XHR */
class FakeXhr {
  static last: FakeXhr | undefined;
  static respondWith = HTTP_NO_CONTENT;
  method = '';
  url = '';
  status = 0;
  withCredentials = true;
  body: FormData | undefined;
  upload: { onprogress?: (event: ProgressEvent) => void } = {};
  onload?: () => void;
  onerror?: () => void;
  onabort?: () => void;

  open(method: string, url: string): void {
    this.method = method;
    this.url = url;
    FakeXhr.last = this;
  }

  send(body: FormData): void {
    this.body = body;
    this.upload.onprogress?.({ lengthComputable: true, loaded: 1, total: 2 } as ProgressEvent);
    this.status = FakeXhr.respondWith;
    this.onload?.();
  }

  abort(): void {
    this.onabort?.();
  }
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

describe('knowledge documents api', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    FakeXhr.respondWith = HTTP_NO_CONTENT;
  });

  it('registers the upload, then completes it', async () => {
    const fetchMock = vi.fn<typeof fetch>();
    fetchMock.mockResolvedValueOnce(json(HTTP_CREATED, { document: {}, upload: ticket }));
    fetchMock.mockResolvedValueOnce(json(HTTP_CREATED, { id: 'd1' }));
    vi.stubGlobal('fetch', fetchMock);

    await createUpload('kb 1', { filename: 'a.pdf', sha256: ABC_SHA256, size_bytes: 3 });
    await completeUpload('kb 1', 'd1');
    const urls = fetchMock.mock.calls.map(([url]) => String(url));
    expect(urls).toEqual([
      '/api/admin/v1/knowledge-bases/kb%201/documents/uploads',
      '/api/admin/v1/knowledge-bases/kb%201/documents/d1/complete',
    ]);
  });

  it('reads the existing document id out of a DOCUMENT_DUPLICATE detail', () => {
    expect(duplicateDocumentId(`已有文档 ${EXISTING_ID}`)).toBe(EXISTING_ID);
    expect(duplicateDocumentId('已有文档')).toBeUndefined();
    expect(duplicateDocumentId(undefined)).toBeUndefined();
  });

  it('hashes files as lowercase hex sha256', async () => {
    // jsdom 的 Blob 没有 arrayBuffer()，浏览器和 Node 的都有
    const file = new NodeBlob(['abc']) as unknown as Blob;
    await expect(fileSha256(file)).resolves.toBe(ABC_SHA256);
  });

  it('reports a missing crypto.subtle (plain http) instead of hashing', async () => {
    vi.stubGlobal('crypto', {});
    await expect(fileSha256(new Blob(['abc']))).rejects.toBeInstanceOf(Sha256UnavailableError);
  });

  it('posts the signed fields before the file, without cookies, reporting progress', async () => {
    vi.stubGlobal('XMLHttpRequest', FakeXhr);
    const onProgress = vi.fn();
    const file = new Blob(['abc']);
    await uploadToStorage(ticket, file, { onProgress });

    const xhr = FakeXhr.last;
    expect(xhr?.method).toBe('POST');
    expect(xhr?.url).toBe(ticket.url);
    expect(xhr?.withCredentials).toBe(false);
    expect([...(xhr?.body?.keys() ?? [])]).toEqual(['key', 'policy', 'x-amz-signature', 'file']);
    expect(onProgress).toHaveBeenCalledWith(HALF);
  });

  it('rejects with the storage status when the upload is refused', async () => {
    vi.stubGlobal('XMLHttpRequest', FakeXhr);
    FakeXhr.respondWith = HTTP_FORBIDDEN;
    const error = await uploadToStorage(ticket, new Blob(['abc'])).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(StorageUploadError);
    expect((error as StorageUploadError).status).toBe(HTTP_FORBIDDEN);
  });
});
